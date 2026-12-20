#!/usr/bin/env python3
"""Unit test for the lag logic of flux-deploy-lag.py (tsk-2026-12-20-501). Run: python3 hack/ops/test_flux_deploy_lag.py"""
import datetime as dt
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "..", "kubernetes", "main", "apps", "observability", "flux-alerts", "app",
                    "flux-deploy-lag.py")
spec = importlib.util.spec_from_file_location("fdl", PATH)
fdl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fdl)

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)


def ago(m):
    return (NOW - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")


F = [{"filename": "kubernetes/x.yaml"}]


class T(unittest.TestCase):
    def test_in_sync(self):
        self.assertEqual(fdl.judge("identical", [], None, "success", NOW), [])

    def test_only_unwatched_changes_are_fine(self):
        self.assertEqual(fdl.watched_changed([{"filename": "ops/changes.jsonl"}, {"filename": "docs/a.md"}]), [])
        self.assertEqual(fdl.judge("ahead", [], ago(500), "success", NOW), [])

    def test_lag_young_is_fine(self):
        self.assertEqual(fdl.judge("ahead", ["kubernetes/x"], ago(29), "success", NOW), [])

    def test_lag_old_alerts(self):
        p = fdl.judge("ahead", ["kubernetes/x"], ago(31), "success", NOW)
        self.assertEqual(len(p), 1)
        self.assertTrue(p[0].startswith("LAG"))

    def test_clock_starts_at_oldest_unapplied_commit(self):
        # a newer commit later does not matter: only the oldest date is passed in
        self.assertEqual(len(fdl.judge("ahead", ["kubernetes/x"], ago(120), "success", NOW)), 1)

    def test_revert_leaves_no_diff_so_no_lag(self):
        self.assertEqual(fdl.judge("ahead", [], ago(600), "success", NOW), [])

    def test_threshold_is_configurable(self):
        self.assertEqual(len(fdl.judge("ahead", ["kubernetes/x"], ago(11), None, NOW, minutes=10)), 1)

    def test_applied_not_ancestor_alerts(self):
        for st in ("behind", "diverged"):
            self.assertTrue(fdl.judge(st, [], None, "success", NOW)[0].startswith("LAG"))

    def test_failed_promote_alerts_even_in_sync(self):
        for c in ("failure", "timed_out"):
            p = fdl.judge("identical", [], None, c, NOW)
            self.assertEqual(len(p), 1)
            self.assertTrue(p[0].startswith("PROMOTE"))

    def test_both(self):
        self.assertEqual(len(fdl.judge("ahead", ["kubernetes/x"], ago(90), "failure", NOW)), 2)

    def test_watched_paths(self):
        for p in (".sourceignore", "kubernetes/main/a.yaml", "infrastructure/b"):
            self.assertTrue(fdl.is_watched(p), p)
        for p in ("kubernetes-notes.md", "infrastructure.md", "hack/ops/x.py", ".github/workflows/a.yaml", ""):
            self.assertFalse(fdl.is_watched(p), p)

    def test_rename_out_of_watched_counts(self):
        self.assertEqual(fdl.watched_changed([{"filename": "docs/a", "previous_filename": "kubernetes/a"}]), ["docs/a"])

    def test_applied_sha(self):
        self.assertEqual(fdl.applied_sha("refs/heads/deploy@sha1:abc123"), "abc123")
        self.assertEqual(fdl.applied_sha(""), "")

    def test_last_conclusion_skips_cancelled(self):
        runs = [{"conclusion": "cancelled"}, {"conclusion": "failure"}, {"conclusion": "success"}]
        self.assertEqual(fdl.last_conclusion(runs), "failure")
        self.assertIsNone(fdl.last_conclusion([]))


if __name__ == "__main__":
    unittest.main()
