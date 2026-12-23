"""Offline tests for pqc_residual_weekly.py: fake check script, no network, no card endpoint, no push."""
import datetime, importlib.util, io, json, os, tempfile, unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("pqc_residual_weekly", os.path.join(HERE, "pqc_residual_weekly.py"))
w = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(w)

DAY = datetime.datetime(2026, 12, 28, 10, 20)


class Weekly(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "s", "weekly.json")
        self.posts, self.ok = [], True
        self.orig = w.probe.post_card
        w.probe.post_card = lambda p, u, t: (self.posts.append(p), (self.ok, "fake"))[1]

    def tearDown(self):
        w.probe.post_card = self.orig
        self.tmp.cleanup()

    def run_w(self, body, *extra, now=DAY):
        script = os.path.join(self.tmp.name, "check.sh")
        with open(script, "w") as f:
            f.write(body)
        with redirect_stdout(io.StringIO()):
            return w.main(["--check", script, "--state-file", self.state, "--no-push"] + list(extra), now=now)

    def test_pass_is_silent(self):
        self.assertEqual(self.run_w("exit 0\n"), 0)
        self.assertEqual(self.posts, [])

    def test_fail_then_resolved(self):
        self.assertEqual(self.run_w("echo '10:00:00Z FAIL ceph ms modes'; exit 1\n"), 1)
        self.assertEqual(self.posts[-1]["status"], "firing")
        self.assertIn("ceph ms modes", self.posts[-1]["alerts"][0]["annotations"]["description"])
        self.assertEqual(self.run_w("exit 0\n"), 0)
        self.assertEqual(self.posts[-1]["status"], "resolved")
        self.run_w("exit 0\n")
        self.assertEqual(len(self.posts), 2)

    def test_resolve_retried_when_post_fails(self):
        self.run_w("exit 1\n")
        self.ok = False
        self.assertEqual(self.run_w("exit 0\n"), 1)
        with open(self.state) as f:
            self.assertTrue(json.load(f)["failing"])

    def test_timeout_and_missing_script_fail(self):
        self.assertEqual(self.run_w("sleep 20\n", "--timeout", "1"), 1)
        self.assertIn("timed out", self.posts[-1]["alerts"][0]["annotations"]["description"])
        with redirect_stdout(io.StringIO()):
            rc = w.main(["--check", "/nonexistent", "--state-file", self.state, "--no-push"], now=DAY)
        self.assertEqual(rc, 1)
        self.assertEqual(self.posts[-1]["status"], "firing")

    def test_quiet_hours_and_dry_run(self):
        self.assertEqual(self.run_w("exit 1\n", now=datetime.datetime(2026, 12, 28, 23, 5)), 3)
        self.assertEqual(self.run_w("exit 1\n", "--dry-run"), 1)
        self.assertEqual(self.posts, [])
        self.assertFalse(os.path.exists(self.state))


if __name__ == "__main__":
    unittest.main()
