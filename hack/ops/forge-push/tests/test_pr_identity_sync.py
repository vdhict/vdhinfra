#!/usr/bin/env python3
"""Tests for forge-identities.py pr-identity-sync (tsk-2026-12-22-102). Fake forge DB: no network, no kubectl.
Run: python3 -I hack/ops/forge-push/tests/test_pr_identity_sync.py
"""
import importlib.util
import pathlib
import sys
import unittest
from unittest import mock

FP = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FP.parent / "lib"))
spec = importlib.util.spec_from_file_location("forge_identities", FP / "forge-identities.py")
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)

REPOS = ["VDHICT/a", "VDHICT/b", "VDHICT/c"]


class T(unittest.TestCase):
    def test_all_covered_is_empty(self):
        rules = {r.lower(): ("1", "[1,7]") for r in REPOS}
        p = fi.plan_sync(REPOS, {r.lower() for r in REPOS}, rules, 7, {r.lower() for r in REPOS})
        self.assertEqual((p["team"], p["rule"], p["token"], p["no_rule"]), ([], [], [], []))

    def test_missing_only_added(self):
        rules = {"vdhict/a": ("1", "[1,7]"), "vdhict/b": ("2", "[1]"), "vdhict/c": ("3", "[]")}
        p = fi.plan_sync(REPOS, {"vdhict/a"}, rules, 7, {"vdhict/a", "vdhict/b"})
        self.assertEqual(p["team"], ["vdhict/b", "vdhict/c"])
        self.assertEqual(p["rule"], [("vdhict/b", "2"), ("vdhict/c", "3")])
        self.assertEqual(p["token"], ["vdhict/c"])

    def test_no_rule_is_skipped_not_created(self):
        p = fi.plan_sync(["VDHICT/a"], set(), {}, 7, set())
        self.assertEqual(p["rule"], [])
        self.assertEqual(p["no_rule"], ["vdhict/a"])

    def test_dry_run_writes_nothing(self):
        state = (7, 3, set(), set(), {"vdhict/a": ("1", "[1]")})
        with mock.patch.object(fi, "read_sync_state", return_value=state), \
             mock.patch.object(fi, "REG", {"control_repo": "VDHICT/ctl", "keys": [
                 {"repo": "VDHICT/a", "status": "active"}, {"repo": "VDHICT/ctl", "status": "active"},
                 {"repo": "VDHICT/p", "status": "planned"}]}), \
             mock.patch.object(fi.fat, "sql", side_effect=AssertionError("write in dry run")), \
             mock.patch.object(fi.fat, "restrict_to_repo", side_effect=AssertionError("write in dry run")), \
             mock.patch.object(fi.fat, "temp_token", side_effect=AssertionError("token in dry run")):
            p = fi.pr_sync(False)
        self.assertEqual(p["team"], ["vdhict/a"])  # control and planned repos are not in scope


if __name__ == "__main__":
    unittest.main(verbosity=1)
