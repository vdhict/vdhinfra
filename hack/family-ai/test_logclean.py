#!/usr/bin/env python3
"""tsk-2026-12-23-502 (Argus 524-1): start-up cleanup of the Hermes log files, components/logscrub-rev/logclean.sh.

    python3 -I hack/family-ai/test_logclean.py [-v]

Made-up files only.
"""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SH = ROOT / "kubernetes/main/apps/family-ai/hermes/components/logscrub-rev/logclean.sh"
LOGS = ["logs/agent.log", "logs/agent.log.1", "logs/agent.log.3", "logs/gateway.log", "logs/gateway.log.2",
        "logs/errors.log", "logs/errors.log.1", "logs/gateway-stdio.log", "logs/gateways/default/current",
        "logs/gateways/default/@400000006000.s", "logs/gateways/default/@400000006001.u"]
KEEP = ["sessions/s.json", "memories/m.md", "state.db", "state.db-wal", "logs/state.db", "logs/gateway-exit-diag.log",
        "logs/agent.log.db", "logs/gateways/default/state", "config.yaml", "other/agent.log"]


class LogClean(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name) / "data"
        self.d.mkdir()
        self.mark = self.d / ".family-ai-logclean-502-1"
        self.status = Path(tmp.name) / "termination-log"

    def plant(self, names=LOGS + KEEP):
        for rel in names:
            p = self.d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("made-up")

    def left(self, names):
        return [r for r in names if (self.d / r).exists()]

    def run_sh(self):
        env = {"PATH": os.environ["PATH"], "LOGCLEAN_DATA": str(self.d), "LOGCLEAN_STATUS": str(self.status)}
        r = subprocess.run(["/bin/sh", str(SH)], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        return r.stdout

    def test_removes_only_the_known_log_files(self):
        self.plant()
        out = self.run_sh()
        self.assertEqual(self.left(LOGS), [])
        self.assertEqual(self.left(KEEP), KEEP)
        self.assertEqual(out, f"logclean: removed {len(LOGS)} log files, failed 0\n")
        self.assertEqual(self.status.read_text(), f"removed {len(LOGS)} log files, failed 0\n")
        self.assertTrue(self.mark.exists())

    def test_once_then_again_after_seven_days(self):
        self.plant()
        self.run_sh()
        self.plant(LOGS)
        out = self.run_sh()
        self.assertEqual(out, "logclean: skipped, last clean less than 7 days ago\n")
        self.assertEqual(self.status.read_text(), "skipped, last clean less than 7 days ago\n")
        self.assertEqual(self.left(LOGS), LOGS)
        self.mark.write_text(f"{int(time.time()) - 8 * 86400}\n")
        self.run_sh()
        self.assertEqual(self.left(LOGS), [])

    def test_broken_marker_means_clean(self):
        self.plant()
        self.mark.write_text("08 x\n")
        self.run_sh()
        self.assertEqual(self.left(LOGS), [])

    def test_symlinks_are_not_followed(self):
        outside = self.d.parent / "outside"
        outside.mkdir()
        (outside / "agent.log").write_text("made-up")
        (outside / "current").write_text("made-up")
        (self.d / "logs/gateways").mkdir(parents=True)
        (self.d / "logs/gateways/default").symlink_to(outside)
        (self.d / "logs/errors.log").symlink_to(outside / "agent.log")
        self.run_sh()
        self.assertTrue((outside / "agent.log").exists() and (outside / "current").exists())
        self.assertFalse((self.d / "logs/errors.log").is_symlink())

    def test_marker_symlink_is_not_followed(self):
        self.plant()
        target = self.d / "state.db"
        self.mark.symlink_to(target)
        self.run_sh()
        self.assertEqual(target.read_text(), "made-up")
        self.assertTrue(self.mark.is_file() and not self.mark.is_symlink())

    def test_marker_fifo_does_not_block(self):
        self.plant()
        os.mkfifo(self.mark)
        self.run_sh()
        self.assertEqual(self.left(LOGS), [])
        self.assertTrue(self.mark.is_file())

    @unittest.skipIf(os.getuid() == 0, "root ignores permissions")
    def test_unreadable_log_directory_is_a_failure(self):
        for rel in ("logs/gateways/default", "logs/gateways", "logs"):
            self.plant()
            (self.d / rel).chmod(0)
            try:
                out = self.run_sh()
            finally:
                (self.d / rel).chmod(0o700)
            self.assertNotIn("failed 0", out, rel)
            self.assertFalse(self.mark.exists(), rel)

    @unittest.skipIf(os.getuid() == 0, "root ignores permissions")
    def test_failure_exits_zero_and_retries(self):
        self.plant(["logs/agent.log"])
        (self.d / "logs").chmod(0o500)
        self.addCleanup((self.d / "logs").chmod, 0o700)
        out = self.run_sh()
        self.assertEqual(out, "logclean: removed 0 log files, failed 1\n")
        self.assertEqual(self.status.read_text(), "removed 0 log files, failed 1, marker not written\n")
        self.assertFalse(self.mark.exists())

    def test_unwritable_volume_exits_zero(self):
        self.d = self.d / "missing"
        out = self.run_sh()
        self.assertEqual(out, "logclean: marker not written\nlogclean: removed 0 log files, failed 0\n")
        self.assertEqual(self.status.read_text(), "removed 0 log files, failed 0, marker not written\n")

    def test_unwritable_status_is_silent(self):
        self.status.mkdir()  # A directory cannot be opened for writing, even as root.
        self.plant()
        self.assertEqual(self.run_sh(), f"logclean: removed {len(LOGS)} log files, failed 0\n")
        self.assertEqual(self.left(LOGS), [])
        self.assertEqual(self.run_sh(), "logclean: skipped, last clean less than 7 days ago\n")


if __name__ == "__main__":
    unittest.main()
