#!/usr/bin/env python3
"""Unit test for the lag logic of flux-deploy-lag.py (tsk-2026-12-20-501). Run: python3 hack/ops/test_flux_deploy_lag.py"""
import datetime as dt
import contextlib
import importlib.util
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "..", "kubernetes", "main", "apps", "observability", "flux-alerts", "app",
                    "flux-deploy-lag.py")
spec = importlib.util.spec_from_file_location("fdl", PATH)
fdl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fdl)

NOW = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc)


def ago(m):
    return (NOW - dt.timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")


def diff(*paths):
    return b"".join(b"diff --git a/%s b/%s\nindex 1..2 100644\n+ x\n" % ((p, p) if isinstance(p, bytes) else p)
                    for p in paths)


def patch_mail(minutes):
    t = dt.datetime.now(dt.timezone(dt.timedelta(hours=1))) - dt.timedelta(minutes=minutes)
    return b"From abc Mon Sep 17 00:00:00 2001\nFrom: x <x@example.org>\nDate: %s\nSubject: [PATCH] y\n" % (
        t.strftime("%a, %d %b %Y %H:%M:%S %z").encode())


def patch_commit(minutes, *paths):
    return patch_mail(minutes) + b"---\n" + diff(*paths) + b"-- \n2.0\n\n"


A, M = "a" * 40, "b" * 40


class GitHub:
    """Stands in for urlopen. An int answer is that HTTP error; api.github.com is out of calls unless `runs` is set."""

    def __init__(self, main=M, ahead=b"", back=b"", patch=b"", runs=403, refs=None):
        self.refs = refs or b"003f%s refs/heads/deploy\n003d%s refs/heads/main\n" % (A.encode(), main.encode())
        self.ahead, self.back, self.patch, self.runs, self.urls = ahead, back, patch, runs, []

    def __call__(self, req, timeout=None, context=None):
        url = req.full_url
        self.urls.append(url)
        if "api.github.com" in url:
            body = self.runs
        elif "info/refs" in url:
            body = self.refs
        elif url.endswith("%s...%s.diff" % (M, A)):
            body = self.back
        elif url.endswith(".diff"):
            body = self.ahead
        else:
            body = self.patch
        if isinstance(body, int):
            raise urllib.error.HTTPError(url, body, "x", {"x-ratelimit-remaining": "0" if body == 403 else "9"}, None)
        return io.BytesIO(body)


def run(github):
    out = io.StringIO()
    with mock.patch.object(fdl, "cluster_revision", lambda: "refs/heads/deploy@sha1:" + A), \
            mock.patch.object(fdl.urllib.request, "urlopen", github), contextlib.redirect_stdout(out):
        return fdl.main([]), out.getvalue()


def runs(conclusion):
    return json.dumps({"workflow_runs": [{"conclusion": conclusion}]}).encode()


class T(unittest.TestCase):
    def test_job_deadline_leaves_room_for_a_cold_image_pull(self):
        # tsk-2026-12-21-901: a 2m6s pull was killed by a 120 s deadline.
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                            "kubernetes/main/apps/observability/flux-alerts/app/cronjob.yaml")
        with open(path) as f:
            text = f.read()
        deadline = int(text.split("activeDeadlineSeconds: ")[1].split()[0])
        self.assertGreaterEqual(deadline, 300)
        self.assertLess(deadline, 600)  # schedule is every 10 min, concurrencyPolicy Forbid

    def test_in_sync(self):
        self.assertEqual(fdl.judge("identical", [], None, "success", NOW), [])

    def test_only_unwatched_changes_are_fine(self):
        self.assertEqual(fdl.watched_changed(diff(b"ops/changes.jsonl", b"docs/a.md")), [])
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
        self.assertTrue(fdl.judge("diverged", [], None, "success", NOW)[0].startswith("LAG"))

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
        self.assertEqual(fdl.watched_changed(diff((b"kubernetes/a", b"docs/a"))), ["docs/a"])

    def test_applied_sha(self):
        self.assertEqual(fdl.applied_sha("refs/heads/deploy@sha1:abc123"), "abc123")
        self.assertEqual(fdl.applied_sha(""), "")

    def test_last_conclusion_skips_cancelled(self):
        runs = [{"conclusion": "cancelled"}, {"conclusion": "failure"}, {"conclusion": "success"}]
        self.assertEqual(fdl.last_conclusion(runs), "failure")
        self.assertIsNone(fdl.last_conclusion([]))

    def test_diff_content_and_quoted_names(self):
        body = diff(b"docs/a") + b"+diff --git a/kubernetes/fake b/kubernetes/fake\n"
        self.assertEqual(fdl.watched_changed(body), [])
        self.assertEqual(len(fdl.watched_changed(b'diff --git "a/kubernetes/\\303\\251" "b/kubernetes/\\303\\251"\n')), 1)

    # main() with the API limit used up (HTTP 403, remaining 0): the false alarm of 2026-12-21
    def test_limit_used_up_in_sync_is_no_alarm(self):
        gh = GitHub(main=A)
        rc, out = run(gh)
        self.assertEqual(rc, 0, out)
        self.assertIn("promote status not read", out)
        self.assertEqual(len(gh.urls), 2)

    def test_limit_used_up_unwatched_change_is_no_alarm(self):
        rc, out = run(GitHub(ahead=diff(b"ops/changes.jsonl")))
        self.assertEqual(rc, 0, out)

    def test_limit_used_up_real_lag_still_alerts(self):
        rc, out = run(GitHub(ahead=diff(b"docs/a", b"kubernetes/x.yaml"), patch=patch_mail(45)))
        self.assertEqual(rc, 1, out)
        self.assertIn("LAG", out)

    def test_young_change_is_no_alarm(self):
        rc, out = run(GitHub(ahead=diff(b"kubernetes/x.yaml"), patch=patch_mail(10)))
        self.assertEqual(rc, 0, out)

    def test_lag_too_long_for_a_patch_alerts(self):
        rc, out = run(GitHub(ahead=diff(b"kubernetes/x.yaml"), patch=b"\n\n<!DOCTYPE html>"))
        self.assertEqual(rc, 1, out)
        self.assertIn("age unknown", out)

    def test_clock_starts_at_oldest_watched_commit_not_oldest_commit(self):
        # 2026-12-22 07:50: ops/ log commits from hours before must not age a kubernetes/ change made a minute ago
        patch = patch_commit(167, b"ops/changes.jsonl") + patch_commit(100, b"ops/x") + patch_commit(1, b"kubernetes/x.yaml")
        rc, out = run(GitHub(ahead=diff(b"kubernetes/x.yaml"), patch=patch))
        self.assertEqual(rc, 0, out)

    def test_old_watched_commit_after_young_unwatched_still_alerts(self):
        patch = patch_commit(60, b"ops/a") + patch_commit(45, b"docs/a", b"kubernetes/x.yaml") + patch_commit(2, b"ops/b")
        rc, out = run(GitHub(ahead=diff(b"kubernetes/x.yaml"), patch=patch))
        self.assertEqual(rc, 1, out)
        self.assertIn("LAG", out)

    def test_no_watched_commit_in_the_patch_falls_back_to_the_oldest(self):
        rc, out = run(GitHub(ahead=diff(b"kubernetes/x.yaml"), patch=patch_commit(90, b"ops/a")))
        self.assertEqual(rc, 1, out)

    def test_applied_has_changes_main_lacks(self):
        rc, out = run(GitHub(back=diff(b"docs/a")))
        self.assertEqual(rc, 1, out)

    def test_failed_promote_alerts_when_api_answers(self):
        self.assertEqual(run(GitHub(main=A, runs=runs("failure")))[0], 1)
        self.assertEqual(run(GitHub(main=A, runs=runs("success")))[0], 0)

    def test_blind_lag_check_fails(self):
        for gh in (GitHub(refs=b"<html>"), GitHub(ahead=b"<html>"), GitHub(ahead=500), GitHub(ahead=429),
                   GitHub(ahead=diff(b"kubernetes/x"), patch=500), GitHub(main=A, runs=404), GitHub(main=A, runs=500)):
            rc, out = run(gh)
            self.assertEqual(rc, 2, out)
            self.assertIn("could not check", out)


if __name__ == "__main__":
    unittest.main()
