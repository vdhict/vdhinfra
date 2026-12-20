#!/usr/bin/env python3
"""Tests for flux-stuck.py (tsk-2026-12-20-147). Run: python3 hack/ops/test_flux_stuck.py"""
import datetime as dt
import importlib.util
import os
import unittest

spec = importlib.util.spec_from_file_location("fs", os.path.join(os.path.dirname(__file__), "flux-stuck.py"))
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)
NOW = dt.datetime(2026, 12, 20, 15, 0, tzinfo=dt.timezone.utc)


def item(kind, name, status, reason, mins, message="", suspend=False):
    t = (NOW - dt.timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"kind": kind, "metadata": {"namespace": "ns", "name": name}, "spec": {"suspend": suspend},
            "status": {"conditions": [{"type": "Ready", "status": status, "reason": reason, "message": message,
                                       "lastTransitionTime": t}]}}


class T(unittest.TestCase):
    def run_(self, items, minutes=20):
        return fs.evaluate(items, minutes, NOW)

    def test_waiting_on_parent_is_not_stuck(self):
        s, w = self.run_([item("Kustomization", "a", "False", "DependencyNotReady", 90)])
        self.assertEqual((s, w), ([], 1))

    def test_progressing_for_long_is_stuck_but_short_is_not(self):
        s, _ = self.run_([item("Kustomization", "b", "Unknown", "Progressing", 90),
                          item("Kustomization", "c", "Unknown", "Progressing", 3)])
        self.assertEqual([x[0] for x in s], ["Kustomization/ns/b"])

    def test_missing_ready_condition_counts_from_creation(self):
        it = {"kind": "HelmRelease", "metadata": {"namespace": "ns", "name": "n",
              "creationTimestamp": "2026-12-20T14:00:00Z"}, "spec": {}, "status": {}}
        s, _ = self.run_([it])
        self.assertEqual(len(s), 1)

    def test_failed_for_long_is_stuck(self):
        s, _ = self.run_([item("HelmRelease", "h", "False", "UpgradeFailed", 30)])
        self.assertEqual([x[0] for x in s], ["HelmRelease/ns/h"])

    def test_failed_recently_is_not_yet(self):
        s, _ = self.run_([item("Kustomization", "k", "False", "BuildFailed", 5)])
        self.assertEqual(s, [])

    def test_suspended_and_ready_ignored(self):
        s, _ = self.run_([item("Kustomization", "k", "False", "BuildFailed", 99, suspend=True),
                          item("Kustomization", "r", "True", "ReconciliationSucceeded", 99)])
        self.assertEqual(s, [])

    def test_externalsecret_counts_whatever_the_reason(self):
        s, _ = self.run_([item("ExternalSecret", "e", "False", "SecretSyncedError", 45)])
        self.assertEqual(len(s), 1)


if __name__ == "__main__":
    unittest.main()
