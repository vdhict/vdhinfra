#!/usr/bin/env python3
"""Offline test for the login password source of chg-2026-10-21-001-dsm.sh (tsk-2026-12-20-124).

kubectl, curl and python3 are stubs on PATH; no network, no real secret.
"""
import os
import pathlib
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "chg-2026-10-21-001-dsm.sh"
STUBS = {
    "kubectl": 'case "$*" in *configmap*) echo "BEGIN CERTIFICATE";; *) echo dG9r;; esac',
    "python3": 'printf "user\\nitem-password\\n123456\\n"',
    "curl": 'case "$*" in *"-K -"*) cat > "$CAPTURE"; echo "{\\"success\\":true,\\"data\\":{\\"sid\\":\\"s\\"}}";; esac',
}


class LoginPassword(unittest.TestCase):
    def login(self, override):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "bin").mkdir()
            for name, body in STUBS.items():
                stub = tmp / "bin" / name
                stub.write_text("#!/bin/sh\n" + body + "\n")
                stub.chmod(0o755)
            if override is not None:
                shared = tmp / ".cache/vdhnas01-dsm"
                shared.mkdir(parents=True)
                (shared / "atlas-ops.pw").write_text(override)
            env = {
                "HOME": str(tmp),
                "PATH": f"{tmp}/bin:{os.environ['PATH']}",
                "CAPTURE": str(tmp / "sent"),
                "DSM_STATE_DIR": str(tmp / "job-state"),  # each job has its own state dir
            }
            run = subprocess.run([str(SCRIPT), "login"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertNotIn("password", run.stdout + run.stderr)
            return (tmp / "sent").read_text()

    def test_override_file_wins_for_a_job_with_its_own_state_dir(self):
        sent = self.login("rotated-password\n")
        self.assertIn("passwd=rotated-password", sent)
        self.assertIn("account=user", sent)
        self.assertIn("otp_code=123456", sent)

    def test_file_without_newline_works(self):
        self.assertIn("passwd=rotated-password", self.login("rotated-password"))

    def test_without_or_with_empty_file_the_item_is_used(self):
        self.assertIn("passwd=item-password", self.login(None))
        self.assertIn("passwd=item-password", self.login(""))


if __name__ == "__main__":
    unittest.main()
