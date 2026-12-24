#!/usr/bin/env python3
"""Real-server proof of migrate.py (all phases), made-up data only: old MinIO on 9000, Silo on 9100, both in this pod.

Small data set on emptyDir, so no load on a node. Ends with MIGRATE_DRILL=PASS or MIGRATE_DRILL=FAIL step=... in the
termination message. Not proven here: the Services, network policy and secret of the production pod.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

import migrate

MC = os.environ.get("MC", "mc")
ROOT, PASSWORD = os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"]
STEP = "start"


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


def phase(name, expect=0):
    step(f"phase-{name}" if not expect else f"refuse-{name}")
    env = dict(os.environ, PHASE=name, SOURCE="http://127.0.0.1:9000", DESTINATION="http://127.0.0.1:9100",
               MC_CONFIG_DIR="/tmp/mc-migrate", LIMIT="60MiB")
    r = subprocess.run([sys.executable, "-B", "/s/migrate.py"], env=env, capture_output=True, text=True, timeout=300)
    print(r.stdout, end="", flush=True)
    if r.returncode != expect:
        raise migrate.Fail(f"migrate {name} rc={r.returncode}: {r.stdout.strip()[-300:]}")
    return r.stdout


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
    print(result)
    with open("/dev/termination-log", "w") as f:
        f.write(result[:4000])
    sys.exit(0 if result.endswith("PASS") else 1)
