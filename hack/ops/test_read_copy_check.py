"""read-copy-check.py: setup and freshness of an OPS_READ_COPY directory. No real ops data."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("rcc", Path(__file__).with_name("read-copy-check.py"))
rcc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rcc)


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.join(os.path.realpath(self.tmp.name), "state/ops")
        self.addCleanup(self.tmp.cleanup)

    def fill(self, stamp_age_min=1):
        rcc.init(self.d)
        for n in rcc.NAMES:
            p = os.path.join(self.d, n)
            open(p, "w").write("x\n")
            os.chmod(p, 0o444)
        s = os.path.join(self.d, rcc.STAMP)
        open(s, "w").write("t\n")
        t = time.time() - stamp_age_min * 60
        os.utime(s, (t, t))

    def run_check(self, *extra):
        return rcc.main([*extra, self.d])

    def test_init_makes_700_parent_and_dir(self):
        self.assertEqual(self.run_check("--init"), 0)
        self.assertEqual(os.stat(self.d).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.dirname(self.d)).st_mode & 0o777, 0o700)

    def test_fresh_ok(self):
        self.fill(1)
        self.assertEqual(self.run_check(), 0)

    def test_stale_stamp(self):
        self.fill(60)
        self.assertEqual(self.run_check(), 1)

    def test_missing_stamp_is_stale(self):
        self.fill()
        os.unlink(os.path.join(self.d, rcc.STAMP))
        self.assertEqual(self.run_check(), 1)

    def test_loose_directory_mode(self):
        self.fill()
        os.chmod(self.d, 0o755)
        self.assertEqual(self.run_check(), 2)

    def test_missing_file(self):
        self.fill()
        os.unlink(os.path.join(self.d, "cmdb.yaml"))
        self.assertEqual(self.run_check(), 2)

    def test_group_writable_file(self):
        self.fill()
        os.chmod(os.path.join(self.d, "changes.jsonl"), 0o664)
        self.assertEqual(self.run_check(), 2)

    def test_inside_git_checkout_refused(self):
        os.makedirs(os.path.join(self.tmp.name, "repo/.git"))
        bad = os.path.join(os.path.realpath(self.tmp.name), "repo/ops")
        self.assertEqual(rcc.main(["--init", bad]), 2)
        self.assertFalse(os.path.exists(bad))

    def test_wrong_name_and_symlink(self):
        self.assertEqual(rcc.main(["--init", os.path.join(self.tmp.name, "x")]), 2)
        self.fill()
        link = os.path.join(os.path.realpath(self.tmp.name), "l/ops")
        os.makedirs(os.path.dirname(link))
        os.symlink(self.d, link)
        self.assertEqual(rcc.main([link]), 2)


if __name__ == "__main__":
    unittest.main()
