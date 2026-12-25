#!/usr/bin/env python3
"""Migration pod, MinIO (a) to Silo (b) (docs/runbooks/minio-to-silo-swap.md, "Cut over to Silo"). One phase per Job.

  settings  Silo still empty: bucket settings and IAM export, import, compare
  copy      while production runs: mirror without --remove; a bucket with errors gets two more passes, then FAIL
  final     after the fence on MinIO: list what only Silo has, mirror with --remove, compare settings, content check,
            then the fence again: MinIO that opened in between makes this a FAIL
  check     content check only: SHA-256 and encryption flag of every object on both sides

Fails closed: any read or list error is MIGRATE=FAIL. Prints counts, bucket names and object keys, never a credential.
"""
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import bucket_settings

MC = os.environ.get("MC", "mc")
SHOW = 20
COPY_PASSES = 3
FROM, TO = os.environ.get("FROM", "MinIO"), os.environ.get("TO", "Silo")  # swapped in the Job of the way back


class Fail(Exception):
    pass


def mc(*args):
    r = subprocess.run([MC, *args], capture_output=True)
    if r.returncode:
        raise Fail(f"mc {args[0]} rc={r.returncode}")
    return r.stdout


def lines(*args):
    out = [json.loads(line) for line in mc(*args, "--json").splitlines() if line.strip()]
    if any(o.get("status") == "error" for o in out):
        raise Fail(f"mc {args[0]}: error line")
    return out


def buckets():
    a, b = (sorted(o["key"].rstrip("/") for o in lines("ls", side)) for side in "ab")
    if not a:
        raise Fail(f"no buckets on {FROM}")
    return a, b


def keys(side, bucket):
    return {o["key"] for o in lines("ls", "--recursive", f"{side}/{bucket}") if o.get("type") != "folder"}


def fingerprint(path):
    """(sha256 of the content, encryption flag)."""
    h = hashlib.sha256()
    p = subprocess.Popen([MC, "cat", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    for block in iter(lambda: p.stdout.read(1 << 20), b""):
        h.update(block)
    if p.wait():
        raise Fail(f"mc cat rc={p.returncode} {path[2:]}")
    meta = lines("stat", path)[0].get("metadata", {})
    sse = next((v for k, v in meta.items() if k.lower() == "x-amz-server-side-encryption"), "")
    return h.hexdigest(), sse


def differ(bucket, names, pool):
    def one(key):
        return key, fingerprint(f"a/{bucket}/{key}") != fingerprint(f"b/{bucket}/{key}")

    return sorted(k for k, bad in pool.map(one, names) if bad)


def show(what, names):
    print(f"{what}: {len(names)}", flush=True)
    for name in names[:SHOW]:
        print(f"  {name}")


def check(pool):
    a, b = buckets()
    if a != b:
        raise Fail(f"bucket lists differ: {sorted(set(a) ^ set(b))}")
    total = copied = 0
    for bucket in a:
        x, y = keys("a", bucket), keys("b", bucket)
        if x != y:
            show(f"{bucket} only on {FROM}", sorted(x - y))
            show(f"{bucket} only on {TO}", sorted(y - x))
            raise Fail(f"{bucket}: key lists differ")
        bad = differ(bucket, sorted(x), pool)
        for key in bad:
            mc("cp", "--quiet", "--preserve", f"a/{bucket}/{key}", f"b/{bucket}/{key}")
        if bad:
            show(f"{bucket} copied by key", bad)
            left = differ(bucket, bad, pool)
            if left:
                show(f"{bucket} still different", left)
                raise Fail(f"{bucket}: content differs")
        total += len(x)
        copied += len(bad)
        print(f"{bucket}: {len(x)} objects equal", flush=True)
    print(f"check: {len(a)} buckets, {total} objects equal, {copied} copied by key")


def mirror(bucket, extra):
    r = subprocess.run([MC, "mirror", "--quiet", "--preserve", "--overwrite", *extra, f"a/{bucket}", f"b/{bucket}"],
                       capture_output=True)
    return r.returncode == 0 and b"<ERROR>" not in r.stderr


def fenced(host="minio", port=9000):
    """The Service minio must have no server behind it (the egress policy allows the MinIO pod, so this is real).

    The name must resolve first: a DNS fault raises (MIGRATE=FAIL) instead of looking like a closed fence."""
    socket.getaddrinfo(host, port)
    try:
        socket.create_connection((host, port), timeout=10).close()
    except OSError:
        return True
    return False


def run(phase):
    with ThreadPoolExecutor(int(os.environ.get("THREADS", "8"))) as pool:
        if phase == "settings":
            a, b = buckets()
            if any(keys("b", bucket) for bucket in b):
                raise Fail("Silo is not empty")
            with tempfile.TemporaryDirectory() as tmp:
                if bucket_settings.main(["export", "a", tmp]) or bucket_settings.main(["import", "b", tmp]):
                    raise Fail("settings export or import")
            if bucket_settings.main(["compare", "a", "b"]):
                raise Fail("settings differ")
        elif phase == "copy":
            a, b = buckets()
            if set(a) - set(b):
                raise Fail("buckets missing on Silo: run the settings phase first")
            limit = os.environ.get("LIMIT", "")
            extra = ["--limit-upload", limit] if limit else []
            bad = a
            for _ in range(COPY_PASSES):
                bad = [bucket for bucket in bad if not mirror(bucket, extra)]
                show("buckets with mirror errors", bad)
                if not bad:
                    break
            if bad:
                raise Fail(f"{len(bad)} of {len(a)} buckets still have mirror errors after {COPY_PASSES} passes")
        elif phase == "final":
            if not fenced():
                raise Fail(f"{FROM} still answers on the Service minio: fence it first")
            a, _ = buckets()
            for bucket in a:
                show(f"{bucket} only on {TO} before --remove", sorted(keys("b", bucket) - keys("a", bucket)))
                if not mirror(bucket, ["--remove"]):
                    raise Fail(f"{bucket}: final mirror")
            if bucket_settings.main(["compare", "a", "b"]):
                raise Fail("settings differ")
            check(pool)
            if not fenced():
                raise Fail("a server opened on the Service minio during this phase: fence it and run a new final")
        elif phase == "check":
            check(pool)
        else:
            raise Fail("unknown phase")


def main():
    phase = os.environ.get("PHASE", "")
    try:
        for side in "ab":
            url = os.environ["SOURCE" if side == "a" else "DESTINATION"]
            secret = f"{os.environ['MINIO_ROOT_USER']}\n{os.environ['MINIO_ROOT_PASSWORD']}\n".encode()
            if subprocess.run([MC, "alias", "set", side, url], input=secret, capture_output=True).returncode:
                raise Fail(f"alias {side}")
        run(phase)
    except (Fail, OSError, KeyError, ValueError) as e:
        print(f"MIGRATE=FAIL phase={phase} {e if isinstance(e, Fail) else type(e).__name__}")
        return 1
    print(f"MIGRATE=PASS phase={phase}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
