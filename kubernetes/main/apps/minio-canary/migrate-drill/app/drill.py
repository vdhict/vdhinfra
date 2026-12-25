#!/usr/bin/env python3
"""Real-server proof of migrate.py (all phases, there and back), made-up data only: old MinIO on 9000, Silo on 9100, both in this pod.

Small data set on emptyDir, so no load on a node. Ends with MIGRATE_DRILL=PASS or MIGRATE_DRILL=FAIL step=... in the
termination message. Not proven here: the Services, network policy and secret of the production pod.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

import migrate

MC = os.environ.get("MC", "mc")
ROOT, PASSWORD = os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"]
STEP = "start"
SECONDS = []
OLD, NEW = "http://127.0.0.1:9000", "http://127.0.0.1:9100"


def mc(*args):
    r = subprocess.run([MC, *args], capture_output=True, text=True)
    if r.returncode:
        raise migrate.Fail(f"mc {' '.join(args[:3])} rc={r.returncode}")
    return r.stdout


def step(name):
    global STEP
    STEP = name
    print("step", name, flush=True)


def put(path, data):
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        mc("cp", "--quiet", f.name, path)


def phase(name, expect=0, back=False):
    way = "back-" if back else ""
    step(f"refuse-{way}{name}" if expect else f"phase-{way}{name}")
    env = dict(os.environ, PHASE=name, SOURCE=NEW if back else OLD, DESTINATION=OLD if back else NEW,
               FROM="Silo" if back else "MinIO", TO="MinIO" if back else "Silo",
               MC_CONFIG_DIR="/tmp/mc-migrate", LIMIT="60MiB")
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, "-B", "/s/migrate.py"], env=env, capture_output=True, text=True, timeout=1200)
    took = time.monotonic() - t0
    print(r.stdout, end="", flush=True)
    print(f"seconds {way}{name}={took:.1f} rc={r.returncode}", flush=True)
    if not expect:
        SECONDS.append(f"{way}{name}={took:.0f}s")
    if r.returncode != expect:
        raise migrate.Fail(f"migrate {way}{name} rc={r.returncode}: {r.stdout.strip()[-300:]}")
    return r.stdout


def way_back():
    step("write-on-silo")  # what production writes after the switch, before the way back
    put("new/alpha/after-switch", b"written on silo\n")
    put("new/alpha/big-after-switch", os.urandom(20 * 1024 * 1024))  # multipart, written by Silo
    put("new/beta/dir/obj-1", b"beta 1 SILO UP\n" * 100)  # same size as before
    mc("rm", "new/plain/dir/obj-3")
    step("fence-back")  # final must refuse while something answers on the name minio
    with socket.create_server(("127.0.0.3", 9000)):
        if "fence it first" not in phase("final", expect=1, back=True):
            raise migrate.Fail("final failed for another reason than the fence")
    # phase final also compares the settings. If only that fails, still check the objects before the verdict.
    failed = None
    try:
        phase("final", back=True)
    except migrate.Fail as e:
        failed = e
    phase("check", back=True)
    if failed:
        step("phase-back-final")
        raise migrate.Fail(f"objects equal, but {failed}")
    step("read-back")  # the old server itself reads what Silo wrote, encrypted
    if mc("cat", "old/alpha/after-switch") != "written on silo\n":
        raise migrate.Fail("old MinIO reads other content")
    if "obj-3" in mc("ls", "old/plain/dir/"):
        raise migrate.Fail("delete did not come back")


def main():
    step("wait")
    for alias, port in (("old", 9000), ("new", 9100)):
        for _ in range(60):
            if not subprocess.run([MC, "alias", "set", alias, f"http://127.0.0.1:{port}", ROOT, PASSWORD],
                                  capture_output=True).returncode:
                break
            time.sleep(2)
        mc("ls", alias)
    step("seed")
    for bucket in ("alpha", "beta", "plain"):
        mc("mb", f"old/{bucket}")
    for bucket in ("alpha", "beta"):
        mc("encrypt", "set", "sse-s3", f"old/{bucket}")
    mc("ilm", "rule", "add", "--expire-days", "7", "old/alpha")
    with tempfile.NamedTemporaryFile("w", suffix=".json") as policy:
        json.dump({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::alpha/*"]}]}, policy)
        policy.flush()
        mc("admin", "policy", "create", "old", "drill-read", policy.name)
    mc("admin", "user", "add", "old", "drill-user", "drill-made-up-password-0001")
    mc("admin", "policy", "attach", "old", "drill-read", "--user", "drill-user")
    for bucket in ("alpha", "beta", "plain"):
        for i in range(5):
            put(f"old/{bucket}/dir/obj-{i}", f"{bucket} {i} made up\n".encode() * 100)
    put("old/alpha/big", os.urandom(20 * 1024 * 1024))  # multipart
    mc("mb", "old/many")
    mc("encrypt", "set", "sse-s3", "old/many")
    with tempfile.TemporaryDirectory() as many:
        for i in range(3000):
            with open(os.path.join(many, f"o{i:04d}"), "wb") as f:
                f.write(os.urandom(1024))
        mc("cp", "--quiet", "--recursive", many + "/", "old/many/")
    phase("settings")
    phase("copy")
    step("change-source")  # what production does between copy and fence
    put("old/alpha/new", b"written after the copy\n")
    put("old/beta/dir/obj-0", b"BETA 0 MADE UP\n" * 100)  # same size as before
    mc("rm", "old/plain/dir/obj-4")
    step("fence-check")
    if migrate.fenced("127.0.0.1", 9000):
        raise migrate.Fail("fenced() does not see a live server")
    phase("final")
    way_back()
    step("corrupt")  # same size, other content: the check must find and repair it
    put("new/alpha/dir/obj-1", b"ALPHA 1 MADE UP\n" * 100)
    if "1 copied by key" not in phase("check"):
        raise migrate.Fail("check did not repair the changed object")
    step("control")  # a key that only one side has must fail
    put("new/beta/extra", b"only on silo\n")
    phase("check", expect=1)


if __name__ == "__main__":
    try:
        main()
        result = "MIGRATE_DRILL=PASS"
    except Exception as e:  # any failure is a FAIL with the step name
        result = f"MIGRATE_DRILL=FAIL step={STEP} {e if isinstance(e, migrate.Fail) else type(e).__name__}"
    result += " " + " ".join(SECONDS)
    print(result)
    with open("/dev/termination-log", "w") as f:
        f.write(result[:4000])
    sys.exit(0 if result.startswith("MIGRATE_DRILL=PASS") else 1)
