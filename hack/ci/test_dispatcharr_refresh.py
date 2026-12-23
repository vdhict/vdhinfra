#!/usr/bin/env python3
"""The guarded nightly list refresh (tsk-2026-10-25-008) against a fake provider and a fake Dispatcharr. Stdlib only.

The same scenarios were run against a real Dispatcharr 0.35.0 (restore included) when the job was built."""
import copy
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/dispatcharr/dispatcharr/bootstrap"
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location("refresh", HERE / "refresh.py")
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)
job.boot.log = lambda *a, **k: None

GROUPS = {1: "NL | A", 2: "BE | B", 3: "FR | C"}
RULES = "1=^NL \\|\n500=^BE \\|"


class Provider:
    def __init__(self):
        self.items = {g * 1000 + n: g for g in GROUPS for n in range(100)}
        self.keep = []  # keep-factor per list call, the last one stays
        self.active = 0
        self.down = False
        self.vod = {"movies": 100, "series": 40}
        self.vod_factor = 1.0

    def get(self, acc, action):
        if self.down:
            raise job.Skip("provider-unreachable")
        if action is None:
            return {"user_info": {"auth": 1, "active_cons": str(self.active)}}
        if action == "get_live_categories":
            return [{"category_id": str(g), "category_name": n} for g, n in GROUPS.items()]
        if action in ("get_vod_categories", "get_series_categories"):
            return [{"category_id": "1", "category_name": "NL | films"}, {"category_id": "2", "category_name": "DE | filme"}]
        if action in ("get_vod_streams", "get_series"):
            n = int(self.vod["movies" if action == "get_vod_streams" else "series"] * self.vod_factor)
            return [{"category_id": "1"}] * n + [{"category_id": "2"}] * 7
        factor = (self.keep.pop(0) if len(self.keep) > 1 else self.keep[0]) if self.keep else 1.0
        rows = list(self.items.items())[: int(len(self.items) * factor)]
        return [{"stream_id": i, "category_id": str(g)} for i, g in rows]


class Dispatcharr:
    """Channels keyed by id; auto sync renumbers unpinned channels in order, like 0.35.0."""

    def __init__(self, provider, accounts=1):
        self.provider, self.rows, self.next_id, self.settings, self.backups = provider, {}, 1, [], {}
        self.accounts = {i: {"id": i, "name": "provider" if i == 1 else "second", "account_type": "XC",
                             "is_active": True, "status": "success", "updated_at": 0, "last_message": ""}
                         for i in range(1, accounts + 1)}
        self.refreshed, self.restores, self.viewers = [], 0, 0
        self.vod, self.vod_on, self.imports, self.vod_keep = {"movies": 0, "series": 0}, False, 0, []
        for acc in self.accounts:
            self.sync(acc)

    def sync(self, acc):
        listed = self.provider.get(None, "get_live_streams")
        chosen = {s["stream_id"]: int(s["category_id"]) for s in listed if int(s["category_id"]) != 3}
        for i, row in list(self.rows.items()):
            if row["auto_created_by"] == acc and row["stream"] not in chosen:
                del self.rows[i]
        have = {r["stream"]: r for r in self.rows.values() if r["auto_created_by"] == acc}
        pinned = {r["override"]["channel_number"] for r in self.rows.values() if r["override"]}
        used = set(pinned) | {r["channel_number"] for r in self.rows.values() if r["auto_created_by"] != acc}
        for stream, group in sorted(chosen.items()):
            number = 1
            while number in used:
                number += 1
            used.add(number)
            if stream in have:
                have[stream]["channel_number"] = number
            else:
                self.rows[self.next_id] = {"id": self.next_id, "stream": stream, "channel_group_id": group,
                                           "channel_number": number, "override": None, "auto_created": True,
                                           "auto_created_by": acc}
                self.next_id += 1

    def numbers(self):
        return {r["stream"]: (i, (r["override"] or {}).get("channel_number", r["channel_number"]))
                for i, r in self.rows.items()}

    def api(self, method, path, body=None, token=None, timeout=60):
        if path == "/proxy/stats/":
            return 200, {"live": {"count": self.viewers}, "vod": {"total_connections": 0},
                         "catchup": {"total_connections": 0}}
        if path.startswith("/api/vod/categories/"):
            return 200, []
        if path.startswith("/api/vod/"):
            return 200, {"count": self.vod[path.split("/")[3]]}
        if method == "PATCH" and path.startswith("/api/m3u/accounts/"):
            if body["enable_vod"] and not self.vod_on:  # switching on imports, as 0.35.0 does
                keep = self.vod_keep.pop(0) if self.vod_keep else 1.0
                self.vod = {k: int(n * keep) for k, n in self.provider.vod.items()}
                self.imports += 1
            self.vod_on = body["enable_vod"]
            return 200, {}
        if path == "/api/m3u/accounts/":
            return 200, list(self.accounts.values())
        if path.startswith("/api/m3u/accounts/"):
            return 200, dict(self.accounts[int(path.split("/")[4])])
        if path == "/api/channels/channels/":
            return 200, copy.deepcopy(list(self.rows.values()))
        if path == "/api/channels/channels/edit/bulk/":
            for item in body:
                self.rows[item["id"]]["override"] = dict(item["override"])
            return 200, {}
        if path == "/api/core/settings/":
            if method == "POST":
                self.settings.append(dict(body, id=len(self.settings) + 1))
                return 201, body
            return 200, copy.deepcopy(self.settings)
        if path.startswith("/api/core/settings/"):
            self.settings[0].update(body)
            return 200, {}
        if path == "/api/backups/create/":
            name = f"dispatcharr-backup-{len(self.backups)}.zip"
            self.backups[name] = copy.deepcopy((self.rows, self.vod, self.vod_on))
            return 202, {"task_id": name}
        if path == "/api/backups/":
            return 200, [{"name": n} for n in self.backups]
        if path.startswith("/api/backups/status/"):
            return 200, {"state": "completed", "result": {"filename": path.split("/")[4]}}
        if path.endswith("/delete/"):
            del self.backups[path.split("/")[3]]
            return 204, None
        if path.endswith("/restore/"):
            self.rows, self.vod, self.vod_on = copy.deepcopy(self.backups[path.split("/")[3]])
            self.restores += 1
            return 202, {"task_id": "r", "task_token": "t"}
        if path.startswith("/api/m3u/refresh/"):
            acc = int(path.split("/")[4])
            self.sync(acc)
            self.refreshed.append(acc)
            self.accounts[acc].update(updated_at=len(self.refreshed), status="success")
            return 202, None
        raise AssertionError(path)


class Night(unittest.TestCase):
    def setUp(self):
        self.provider = Provider()
        self.server = Dispatcharr(self.provider)

    def night(self, vod=""):
        env = {"VOD_CATEGORIES": vod, "VOD_SETTLE": "0",
               "DISPATCHARR_ADMIN_USER": "a", "DISPATCHARR_ADMIN_PASS": "b", "CHANNEL_GROUPS": RULES,
               "SECOND_COUNT_WAIT": "0", "POLL_SECONDS": "0"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(job, "provider_get", self.provider.get), \
                mock.patch.object(job, "apply_groups", lambda *a: None), \
                mock.patch.object(job.boot, "api", self.server.api), \
                mock.patch.object(job.boot, "step_login", lambda *a: "t"), \
                mock.patch.object(job.time, "sleep", lambda s: None):
            job._token["value"] = None
            return job.main()

    def state(self, acc="1"):
        return self.server.settings[0]["value"][acc]

    def assert_untouched(self, reason_nights=1):
        self.assertEqual(self.server.refreshed, [])
        self.assertEqual(len(self.server.rows), 200)
        self.assertEqual(self.state()["skips"], reason_nights)

    def test_full_list_is_refreshed_and_numbers_stay(self):
        before = self.server.numbers()
        del self.provider.items[1003]           # the provider drops one in the middle
        self.provider.items[1500] = 1           # and adds one in a chosen group
        self.provider.items[3500] = 3           # and one in a group that is not chosen
        self.assertEqual(self.night(), 0)
        after = self.server.numbers()
        self.assertEqual(self.server.refreshed, [1])
        self.assertEqual({s: v for s, v in after.items() if s in before},
                         {s: v for s, v in before.items() if s != 1003})
        self.assertIn(1500, after)
        self.assertNotIn(3500, after)
        self.assertEqual(self.state()["skips"], 0)
        self.assertEqual(len(self.server.numbers()), len({n for _, n in after.values()}))

    def test_half_list_is_skipped(self):
        self.provider.keep = [0.5]
        self.assertEqual(self.night(), 0)
        self.assert_untouched()

    def test_second_count_that_differs_is_skipped(self):
        self.provider.keep = [1.0, 0.95]
        self.assertEqual(self.night(), 0)
        self.assert_untouched()

    def test_viewer_in_dispatcharr_is_skipped(self):
        self.server.viewers = 1
        self.assertEqual(self.night(), 0)
        self.assert_untouched()

    def test_viewer_straight_at_the_provider_is_skipped(self):
        self.provider.active = 1
        self.assertEqual(self.night(), 0)
        self.assert_untouched()

    def test_viewer_who_starts_during_the_run_is_skipped(self):
        real, calls = self.provider.get, []

        def get(acc, action):
            calls.append(action)
            if action is None and calls.count(None) == 3:  # the check right before the refresh
                self.provider.active = 1
            return real(acc, action)

        self.provider.get = get
        self.assertEqual(self.night(), 0)
        self.assert_untouched()

    def test_unreachable_provider_reports_on_the_third_night(self):
        self.provider.down = True
        self.assertEqual([self.night(), self.night(), self.night()], [0, 0, 1])
        self.assert_untouched(3)
        self.provider.down = False
        self.assertEqual(self.night(), 0)
        self.assertEqual(self.state()["skips"], 0)

    def test_loss_brings_back_the_copy_then_refreshes_once_more(self):
        before = self.server.numbers()
        self.provider.keep = [1.0, 1.0, 0.2, 1.0]
        self.assertEqual(self.night(), 1)
        self.assertEqual((self.server.restores, self.server.refreshed), (1, [1, 1]))
        self.assertEqual(self.server.numbers(), before)

    def test_loss_twice_ends_on_the_copy(self):
        before = self.server.numbers()
        self.provider.keep = [1.0, 1.0, 0.2, 1.0, 0.2]
        self.assertEqual(self.night(), 1)
        self.assertEqual(self.server.restores, 2)
        self.assertEqual(self.server.numbers(), before)

    def test_loss_with_a_provider_that_stays_half_keeps_the_copy_without_a_second_refresh(self):
        before = self.server.numbers()
        self.provider.keep = [1.0, 1.0, 0.2]
        self.assertEqual(self.night(), 1)
        self.assertEqual((self.server.restores, self.server.refreshed), (1, [1]))
        self.assertEqual(self.server.numbers(), before)

    def break_reads(self, path, times):
        """After the refresh POST, the next `times` reads of `path` answer 502."""
        real, left = self.server.api, [times]

        def api(method, url, body=None, token=None, timeout=60):
            if method == "GET" and url == path and self.server.refreshed and left[0]:
                left[0] -= 1
                return 502, None
            return real(method, url, body, token, timeout)

        self.server.api = api

    def test_one_bad_read_after_the_refresh_still_finds_the_loss(self):
        for path in ("/api/channels/channels/", "/api/m3u/accounts/1/"):
            self.setUp()
            before = self.server.numbers()
            self.provider.keep = [1.0, 1.0, 0.2, 1.0]
            self.break_reads(path, 1)
            self.assertEqual(self.night(), 1, path)
            self.assertEqual(self.server.numbers(), before, path)

    def test_a_refresh_that_cannot_be_read_back_is_undone_and_reported(self):
        before = self.server.numbers()
        self.provider.keep = [1.0, 1.0, 0.2, 1.0]
        self.break_reads("/api/channels/channels/", 5)
        self.assertEqual(self.night(), 1)
        self.assertGreaterEqual(self.server.restores, 1)
        self.assertEqual(self.server.numbers(), before)

    def test_vod_is_imported_after_the_live_list(self):
        self.assertEqual(self.night("^NL"), 0)
        self.assertEqual((self.server.vod, self.server.vod_on), ({"movies": 100, "series": 40}, False))
        self.assertEqual((self.state()["movies"], self.state()["series"]), (100, 40))

    def test_half_a_vod_list_leaves_the_films_alone(self):
        self.night("^NL")
        imports = self.server.imports
        self.provider.vod_factor = 0.5
        self.assertEqual([self.night("^NL"), self.night("^NL"), self.night("^NL")], [0, 0, 1])
        self.assertEqual(self.server.imports, imports)
        self.assertEqual(self.server.vod["movies"], 100)
        self.assertEqual(self.server.refreshed, [1, 1, 1, 1])  # the live list still is refreshed
        self.assertFalse(self.server.vod_on)  # and cannot import VOD by itself

    def test_a_vod_import_that_loses_is_undone(self):
        self.night("^NL")
        self.server.vod_on = False
        self.server.vod_keep = [0.3]
        self.assertEqual(self.night("^NL"), 1)
        self.assertEqual((self.server.vod, self.server.vod_on), ({"movies": 100, "series": 40}, False))

    def test_an_import_that_brings_nothing_is_reported(self):
        self.server.vod_keep = [0.0]
        self.assertEqual(self.night("^NL"), 1)

    def test_each_subscription_is_judged_on_its_own(self):
        self.server = Dispatcharr(self.provider, accounts=2)
        real = self.provider.get

        def get(acc, action):
            rows = real(acc, action)
            half = acc and acc["id"] == 1 and action == "get_live_streams"
            return rows[: len(rows) // 2] if half else rows

        self.provider.get = get
        self.assertEqual(self.night(), 0)
        self.assertEqual(self.server.refreshed, [2])
        self.assertEqual((self.state("1")["skips"], self.state("2")["skips"]), (1, 0))

    def summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "termination-log")
            with mock.patch.dict(os.environ, {"TERMINATION_LOG": path}):
                job.write_summary()
            with open(path) as out:
                text = out.read()
        self.assertLessEqual(len(text.encode()), 4096)
        return json.loads(text)

    def test_the_summary_gives_the_counts_of_the_night(self):
        job._summary.clear()
        self.night("^NL")
        rows = {r["step"]: r for r in self.summary()}
        self.assertEqual(rows["readback"]["channels"], 200)
        self.assertEqual((rows["vod.readback"]["movies"], rows["vod.readback"]["series"]), (100, 40))
        self.assertTrue(rows["done"]["ok"])

    def test_the_summary_says_why_a_night_was_skipped(self):
        job._summary.clear()
        self.server.viewers = 1
        self.night()
        self.assertIn({"step": "skipped", "reason": "watching", "skips": 1}, self.summary())

    def test_a_long_summary_keeps_the_end(self):
        job._summary.clear()
        for n in range(500):
            job.log("skipped", reason="watching", skips=n)
        self.assertEqual(self.summary()[-1]["skips"], 499)

    def test_the_summary_hides_what_the_log_hides(self):
        job._summary.clear()
        job.log("step-error", url="http://host/get.php?password=x", name="NL | A", factor=1.5,
                reason="watching", skips=2, ok=False, left=None)
        self.assertEqual(self.summary(), [{"step": "step-error", "url": "<redacted>", "name": "<redacted>",
                                           "factor": "<redacted>", "reason": "watching", "skips": 2,
                                           "ok": False, "left": None}])

    def test_an_unwritable_summary_does_not_fail_the_run(self):
        with mock.patch.dict(os.environ, {"TERMINATION_LOG": "/nonexistent/x"}):
            job.write_summary()


if __name__ == "__main__":
    unittest.main()
