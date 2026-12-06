#!/usr/bin/python3 -I
# Tests for team-trash-prune.py. Works only inside a fresh temp dir; the real ~/.team-trash is never touched.
# Usage: /usr/bin/python3 -I hack/ops/studio/test_team_trash_prune.py
import datetime
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("ttp", os.path.join(HERE, "team-trash-prune.py"))
ttp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ttp)

TODAY = datetime.date(2026, 12, 20)


class PruneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ttp-test-")
        self.base = os.path.join(self.tmp, ".team-trash")
        os.mkdir(self.base)
        self.outside = os.path.join(self.tmp, "outside")
        os.mkdir(self.outside)
        with open(os.path.join(self.outside, "precious"), "w") as f:
            f.write("x")
        self.lines = []

    def mk(self, name, payload=True):
        p = os.path.join(self.base, name)
        os.mkdir(p)
        if payload:
            with open(os.path.join(p, "blob"), "wb") as f:
                f.write(b"\0" * 4096)
        return p

    def run_prune(self, apply):
        return ttp.prune(self.base, TODAY, apply, self.lines.append)

    def test_literal_base(self):
        self.assertEqual(ttp.BASE, "/Users/sheijden/.team-trash")

    def test_old_dated_dir_removed_on_apply(self):
        self.mk("2026-12-06")   # 14 days
        self.mk("2026-12-12")   # 8 days
        self.assertEqual(self.run_prune(True), ["2026-12-06", "2026-12-12"])
        self.assertEqual(os.listdir(self.base), [])

    def test_seven_days_and_newer_kept(self):
        for n in ("2026-12-13", "2026-12-20", "2026-12-25"):  # 7 days, today, future
            self.mk(n)
        self.assertEqual(self.run_prune(True), [])
        self.assertEqual(sorted(os.listdir(self.base)), ["2026-12-13", "2026-12-20", "2026-12-25"])

    def test_dry_run_deletes_nothing(self):
        self.mk("2026-01-01")
        self.assertEqual(self.run_prune(False), ["2026-01-01"])
        self.assertTrue(os.path.isdir(os.path.join(self.base, "2026-01-01")))
        self.assertTrue(any("would remove 2026-01-01" in l for l in self.lines))

    def test_refuses_other_names_files_and_bad_dates(self):
        self.mk("tmp.SRZ3Ect3qX")
        self.mk("2026-1-01")
        self.mk("2026-02-30")
        self.mk("2026-01-01-extra")
        self.mk("x2026-01-01")
        with open(os.path.join(self.base, "2026-01-02"), "w") as f:
            f.write("file, not dir")
        self.assertEqual(self.run_prune(True), [])
        self.assertEqual(len(os.listdir(self.base)), 6)

    def test_symlink_named_like_date_not_followed(self):
        os.symlink(self.outside, os.path.join(self.base, "2026-01-01"))
        self.assertEqual(self.run_prune(True), [])
        self.assertTrue(os.path.exists(os.path.join(self.outside, "precious")))

    def test_symlink_inside_old_dir_not_followed(self):
        p = self.mk("2026-01-01")
        os.symlink(self.outside, os.path.join(p, "link"))
        self.assertEqual(self.run_prune(True), ["2026-01-01"])
        self.assertTrue(os.path.exists(os.path.join(self.outside, "precious")))

    def test_base_symlink_stops(self):
        link = os.path.join(self.tmp, "trash-link")
        os.symlink(self.outside, link)
        self.assertEqual(ttp.prune(link, TODAY, True, self.lines.append), [])
        self.assertTrue(os.path.exists(os.path.join(self.outside, "precious")))
        self.assertTrue(self.lines[0].startswith("STOP"))

    def test_missing_base_stops(self):
        self.assertEqual(ttp.prune(os.path.join(self.tmp, "nope"), TODAY, True, self.lines.append), [])

    def test_cli_rejects_unknown_args(self):
        self.assertEqual(ttp.main(["x", "--force"]), 2)
        self.assertEqual(ttp.main(["x", "--apply", "--apply"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
