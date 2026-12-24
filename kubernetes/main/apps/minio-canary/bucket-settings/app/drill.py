#!/usr/bin/env python3
"""Real-server proof of bucket_settings.py, made-up data only: old MinIO on 9000, Silo on 9100, both in this pod.

Ends with SETTINGS_DRILL=PASS or SETTINGS_DRILL=FAIL step=... in the termination message.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

import bucket_settings as bs

ROOT, PASSWORD = os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"]
USER, USER_PW = "drill-user", "drill-made-up-password-0001"
STEP = "start"


def mc(*args, ok=True):
    r = subprocess.run([bs.MC, *args], capture_output=True, text=True)
    if (r.returncode == 0) != ok:
        raise bs.Fail(f"mc {' '.join(args[:3])} rc={r.returncode}")
    return r.stdout


def step(name):
    global STEP
    STEP = name
    print("step", name, flush=True)


def main():
    step("wait")
    for alias, port in (("old", 9000), ("new", 9100)):
        for _ in range(60):
            if not subprocess.run([bs.MC, "alias", "set", alias, f"http://127.0.0.1:{port}", ROOT, PASSWORD],
                                  capture_output=True).returncode:
                break
            time.sleep(2)
        mc("ls", alias)
    step("seed")
    with tempfile.NamedTemporaryFile("w", suffix=".json") as policy:
        json.dump({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": ["arn:aws:s3:::alpha/own/*"]}]}, policy)
        policy.flush()
        for b in ("alpha", "beta", "plain"):
            mc("mb", f"old/{b}")
        for b in ("alpha", "beta"):
            mc("encrypt", "set", "sse-s3", f"old/{b}")
        mc("ilm", "rule", "add", "--expire-days", "7", "old/alpha")
        mc("anonymous", "set", "download", "old/beta")
        mc("tag", "set", "old/beta", "owner=drill")
        mc("admin", "policy", "create", "old", "drill-own", policy.name)
    mc("admin", "user", "add", "old", USER, USER_PW)
    mc("admin", "policy", "attach", "old", "drill-own", "--user", USER)
    mc("admin", "user", "svcacct", "add", "--access-key", "drillsvc0001", "--secret-key", USER_PW, "old", USER)
    with tempfile.TemporaryDirectory() as out:
        step("inventory")
        bs.inventory("old")
        step("export-import")
        bs.export("old", out)
        for kind, name in bs.KINDS.items():
            mc("admin", "cluster", kind, "import", "new", os.path.join(out, name))
    step("compare")
    names = []
    differs = bs.compare("old", "new", names)
    step("behaviour")
    try:
        behaviour()
    except bs.Fail as e:
        raise bs.Fail("; ".join([str(e), *names]))
    if differs:  # behaviour passed: the report says what still differs
        step("compare")
        raise bs.Fail("behaviour ok, settings differ: " + "; ".join(names))
    step("control")
    mc("encrypt", "clear", "new/alpha")
    if bs.compare("old", "new") != 1:
        raise bs.Fail("control not found")


def behaviour():
    for name, key in (("user", USER), ("svc", "drillsvc0001")):
        mc("alias", "set", name, "http://127.0.0.1:9100", key, USER_PW, "--api", "S3v4", "--path", "on")
        mc("cp", "/etc/hostname", f"{name}/alpha/own/{name}")
        mc("cp", "/etc/hostname", f"{name}/alpha/other/{name}", ok=False)
    if "SSE-S3" not in mc("stat", "new/alpha/own/user"):
        raise bs.Fail("new object not encrypted")


if __name__ == "__main__":
    try:
        main()
        result = "SETTINGS_DRILL=PASS"
    except Exception as e:  # any failure is a FAIL with the step name
        result = f"SETTINGS_DRILL=FAIL step={STEP} {e if isinstance(e, bs.Fail) else type(e).__name__}"
    print(result)
    with open("/dev/termination-log", "w") as f:
        f.write(result[:4000])  # the kubelet keeps 4096 bytes; names are ASCII
    sys.exit(0 if result.endswith("PASS") else 1)
