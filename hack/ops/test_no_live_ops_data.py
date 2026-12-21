#!/usr/bin/env python3
"""tsk-2026-12-21-118: the ops tests never need the live log, incidents, CMDB or evidence.

    python3 -I hack/ops/test_no_live_ops_data.py [--local]

Runs the ops tests in a copy of the tracked files without those four paths, the shape the repo has once they live in
the private data repo. A test that reads one of them fails here. --local adds the two suites that need the real term
lists on the Mini (test_opslog.py, test-ops-lint.sh).
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIVE = ("ops/changes.jsonl", "ops/incidents.jsonl", "ops/cmdb.yaml", "ops/evidence/")
CI = ("test_ops_redact.py", "test_ops_posture_exemption.py", "test_posture_dedup.py")
LOCAL = ("test_opslog.py", "test-ops-lint.sh")


def main():
    files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True,
                           check=True).stdout.split("\0")
    failed = []
    with tempfile.TemporaryDirectory(prefix="no-live-ops.") as t:
        for f in files:
            if f and not f.startswith(LIVE) and os.path.lexists(ROOT / f):
                (Path(t) / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / f, Path(t) / f, follow_symlinks=False)
        for name in CI + (LOCAL if "--local" in sys.argv[1:] else ()):
            script = Path(t) / "hack/ops" / name
            argv = ["bash", str(script)] if name.endswith(".sh") else [sys.executable, "-I", str(script)]
            p = subprocess.run(argv, cwd=t, capture_output=True, text=True, timeout=900)
            print(f"{'ok  ' if p.returncode == 0 else 'FAIL'} {name}")
            if p.returncode:
                failed.append(name)
                print((p.stdout + p.stderr)[-3000:])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
