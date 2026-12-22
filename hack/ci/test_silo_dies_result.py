#!/usr/bin/env python3
"""The result of the Silo drill must survive the kubelet: 19 containers leave 646 bytes per termination message, and it
keeps the start, not the end. Runs finish() of silo-dies/app/lib.sh offline with long output."""
import pathlib
import subprocess
import tempfile
import unittest

LIB = pathlib.Path(__file__).parents[2] / "kubernetes/main/apps/minio-canary/silo-dies/app/lib.sh"
KEPT = 646


def run(body):
    with tempfile.TemporaryDirectory() as d:
        src = LIB.read_text()
        assert "/dev/termination-log" in src and "/work/result" in src
        src = src.replace("/dev/termination-log", f"{d}/log").replace("/work/result", f"{d}/result")
        src = src.replace("shopt -s inherit_errexit", "shopt -s inherit_errexit 2>/dev/null || true")  # bash 3.2
        pathlib.Path(d, "lib.sh").write_text(src)
        # Earlier steps have already filled the shared result file.
        pathlib.Path(d, "result").write_text("an earlier step left this line behind\n" * 100)
        env = {"PATH": "/usr/bin:/bin", "MINIO_ROOT_USER": "x", "MINIO_ROOT_PASSWORD": "x"}
        p = subprocess.run(["bash", "-c", f". {d}/lib.sh; trap finish EXIT\n{body}"], env=env, capture_output=True)
        return p.returncode, pathlib.Path(d, "log").read_bytes()[:KEPT].decode()


LONG = 'for i in $(seq 1 40); do say "control ok: a long line of this step, number $i"; done\n'


class Result(unittest.TestCase):
    def test_pass_after_long_output(self):
        rc, log = run(LONG + 'say "DRILL=PASS"')
        self.assertEqual(rc, 0)
        self.assertTrue(log.startswith("DRILL=PASS\n"), log)
        self.assertLessEqual(len(log), 600)

    def test_late_failure_keeps_result_and_cause(self):
        rc, log = run(LONG + "ls /nonexistent-silo-dies")
        self.assertNotEqual(rc, 0)
        self.assertTrue(log.startswith("DRILL=FAIL step="), log)
        self.assertIn("cmd=ls /nonexistent-silo-dies", log.splitlines()[0])

    def test_timeout_is_named(self):
        rc, log = run("wait_for 0 false")
        self.assertNotEqual(rc, 0)
        self.assertTrue(log.startswith("DRILL=FAIL"), log)
        self.assertIn("timeout: false", log)

    def test_good_step_leaves_only_its_own_lines(self):
        self.assertEqual(run('say "buckets ok"'), (0, "buckets ok\n\n"))


if __name__ == "__main__":
    unittest.main()
