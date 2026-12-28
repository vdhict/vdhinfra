#!/usr/bin/env python3
"""Local fixtures only. Run with python3 -I hack/ops/test_forge_catchup.py -v."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_rewrite_history import Base, ENV, git


class Catchup(Base):
    def setUp(self):
        super().setUp()
        (self.src / "private.txt").write_text("hello Zorbax\n")
        self.commit("first")
        self.source = self.bare()
        self.work = self.t / "output"
        self.clean = self.work / "clean.git"
        self.leaks = self.t / "gitleaks"
        self.leaks.write_text("#!/bin/sh\nexit 0\n")
        self.leaks.chmod(0o755)
        self.env = {**ENV, "PATH": str(self.t) + os.pathsep + ENV["PATH"],
                    "PKA_FILTER_DIR": str(self.t / "filter")}

    def check_run(self, code, *args):
        r = subprocess.run(["bash", HERE / "forge-catchup.sh", self.source, self.work, self.t / "terms", *args],
                           cwd=self.t, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertNotIn("private.txt", r.stdout)
        self.assertNotIn("zorbax", r.stdout.lower())
        if code == 3:
            self.assertRegex(r.stdout, r"^catchup: REFUSED .+\n$")
        if code == 2:
            self.assertFalse(self.clean.exists())
        return r.stdout

    def initial(self):
        self.assertEqual(self.run_rw(self.source, self.clean).returncode, 0)
        return git(self.clean, "rev-parse", "main").decode().strip()

    def test_current(self):
        old = self.initial()
        self.assertEqual(self.check_run(0, old[:7]), f"catchup: branch=main forge={old} new={old} ahead=0\n")

    def test_two_more(self):
        old = self.initial()
        for msg in ("second", "third"):
            (self.src / "private.txt").write_text(msg + "\n")
            self.commit(msg)
        git(self.source, "fetch", str(self.src), "main:refs/heads/main")
        out = self.check_run(0, old, "main")
        new = git(self.clean, "rev-parse", "main").decode().strip()
        git(self.clean, "merge-base", "--is-ancestor", old, new)
        self.assertEqual(out, f"catchup: branch=main forge={old} new={new} ahead=2\n")

    def test_amended(self):
        old = self.initial()
        git(self.source, "branch", "saved")
        git(self.src, "commit", "--amend", "-qm", "replacement")
        git(self.source, "fetch", str(self.src), "+main:refs/heads/main")
        self.assertIn("not an ancestor", self.check_run(3, old))

    def test_unknown(self):
        self.check_run(3, "0" * 40)

    def test_missing_branch(self):
        self.check_run(3, self.initial(), "missing")

    def test_missing_source_removes_previous_result(self):
        old = self.initial()
        self.source = self.t / "missing.git"
        self.check_run(2, old)

    def test_arguments(self):
        for args in [(), ("ABCDEF1",), ("abcd12",), ("a" * 41,), ("abcd123", "a..b"),
                     ("abcd123", ""), ("abcd123", "main", "extra")]:
            self.check_run(1, *args)

    def test_failed_rewrite_removes_previous_result(self):
        old = self.initial()
        (self.src / 'zorbax "q".txt').write_text("x\n")
        self.commit("quoted")
        git(self.source, "fetch", str(self.src), "main:refs/heads/main")
        self.check_run(2, old)

    def test_failed_scan(self):
        old = self.initial()
        self.leaks.write_text("#!/bin/sh\nexit 12\n")
        self.check_run(2, old)


if __name__ == "__main__":
    unittest.main()
