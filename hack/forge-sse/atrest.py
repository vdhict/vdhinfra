#!/usr/bin/env python3
"""Proof of encryption at rest for MinIO objects (G1 row a, Argus C7, L3). READ-ONLY.

Reads files of the MinIO data volume through `kubectl exec ... cat/ls` (readOnly use, nothing written) and prints
only counts, object names relative to the bucket and booleans. Never prints content.

  atrest.py --prefix forge-backups/forge-pg/forge-pg-enc1 --control forge-backups/forge-pg/forge-pg [--max 40]
            [--iam] [--ns storage] [--deploy minio]

For each sampled object directory (a directory that holds xl.meta):
  sealed  = xl.meta carries a Server-Side-Encryption metadata key (set by MinIO for SSE-S3/SSE-KMS/SSE-C)
  gz@32   = the data part starts with the gzip magic 1f8b after MinIO's 32-byte bitrot hash (single-drive layout)
PASS for --prefix: every sampled object sealed and no part with gz@32 (an encrypted part is random bytes).
The --control prefix is the POSITIVE CONTROL (Argus L3): the plaintext chain must show sealed=False and at least one
gz@32=True base part, otherwise the check itself cannot tell the difference and the result does not count.
--iam additionally checks .minio.sys/config/iam identity files: count of files that still hold a plaintext secretKey.
Exit 0 = PASS, 1 = FAIL, 2 = control invalid or tool error.
"""
import argparse
import os
import subprocess
import sys

KUBECTL = os.environ.get("KUBECTL", "kubectl")
SEAL = b"Server-Side-Encryption"


def kx(ns, deploy, shcmd, binary=False):
    p = subprocess.run([KUBECTL, "-n", ns, "exec", "deploy/" + deploy, "--", "sh", "-c", shcmd],
                       capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("kubectl exec failed rc=%d for a read of a data path" % p.returncode)
    return p.stdout if binary else p.stdout.decode("utf-8", "replace")


def object_dirs(ns, deploy, prefix, limit):
    """object directories under /data/<prefix> (dirs that contain xl.meta), newest names last, at most `limit`."""
    out = kx(ns, deploy, "cd /data/%s && ls -R -1" % prefix)
    cur, dirs = None, []
    for line in out.splitlines():
        if line.endswith(":"):
            cur = line[:-1]
            if cur.startswith("./"):
                cur = cur[2:]
            elif cur == ".":
                cur = ""
            dirs.append([cur, False])
        elif line == "xl.meta" and dirs:
            dirs[-1][1] = True
    objs = [d for d, has in dirs if has]
    return objs[-limit:] if limit else objs


def parts(ns, deploy, base):
    out = kx(ns, deploy, "cd /data/%s && ls -R -1" % base)
    cur, res = None, []
    for line in out.splitlines():
        if line.endswith(":"):
            cur = line[:-1].lstrip("./") if line != "." else ""
        elif line.startswith("part.") and cur is not None:
            res.append((cur + "/" + line).lstrip("/"))
    return res


def check(ns, deploy, prefix, limit):
    n = sealed = gz = unsealed = 0
    for od in object_dirs(ns, deploy, prefix, limit):
        full = prefix + ("/" + od if od else "")
        meta = kx(ns, deploy, "cat /data/%s/xl.meta" % full, binary=True)
        is_sealed = SEAL in meta
        has_gz = False
        for pt in parts(ns, deploy, full)[:1]:
            head = kx(ns, deploy, "dd if=/data/%s/%s bs=1 skip=32 count=2 2>/dev/null" % (full, pt), binary=True)
            has_gz = head[:2] == b"\x1f\x8b"
        n += 1
        sealed += is_sealed
        unsealed += (not is_sealed)
        gz += has_gz
    return n, sealed, unsealed, gz


def iam_plain(ns, deploy):
    users = kx(ns, deploy, "ls /data/.minio.sys/config/iam/users").split()
    plain = 0
    for u in users:
        meta = kx(ns, deploy, "cat /data/.minio.sys/config/iam/users/%s/identity.json/xl.meta" % u, binary=True)
        plain += (b"secretKey" in meta)
    return len(users), plain


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--control")
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--iam", action="store_true")
    ap.add_argument("--ns", default="storage")
    ap.add_argument("--deploy", default="minio")
    a = ap.parse_args()
    rc = 0
    try:
        if a.control:
            n, s, u, g = check(a.ns, a.deploy, a.control, a.max)
            ok = n > 0 and s == 0 and g >= 1
            print("CONTROL plaintext chain: objects=%d sealed=%d gz@32=%d -> %s" % (n, s, g, "valid" if ok else "INVALID (cannot prove anything)"))
            if not ok:
                return 2
        n, s, u, g = check(a.ns, a.deploy, a.prefix, a.max)
        ok = n > 0 and u == 0 and g == 0
        print("TARGET %s: objects=%d sealed=%d unsealed=%d gz@32=%d -> %s" % (a.prefix, n, s, u, g, "PASS" if ok else "FAIL"))
        rc = 0 if ok else 1
        if a.iam:
            tot, plain = iam_plain(a.ns, a.deploy)
            print("IAM identity files: %d, still with plaintext secretKey: %d" % (tot, plain))
    except RuntimeError as e:
        print("ERROR: %s" % e)
        return 2
    return rc


if __name__ == "__main__":
    sys.exit(main())
