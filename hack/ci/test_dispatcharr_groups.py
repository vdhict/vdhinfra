#!/usr/bin/env python3
"""Dispatcharr bootstrap, step 7 and the list refresh (tsk-2026-10-25-008), against a fake API. Stdlib only."""
import contextlib
import importlib.util
import io
import os
import pathlib
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/dispatcharr/dispatcharr/bootstrap/bootstrap.py"
spec = importlib.util.spec_from_file_location("bootstrap", SCRIPT)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)
boot.log = lambda *a, **k: None


class Fake:
    def __init__(self, names, enabled):
        self.groups = [{"id": i, "name": n} for i, n in enumerate(names, 1)]
        self.relations = [{"channel_group": g["id"], "enabled": g["name"] in enabled,
                           "auto_channel_sync": g["name"] in enabled, "custom_properties": {"xc_id": g["id"] * 10}}
                          for g in self.groups]
        self.writes = []

    def api(self, method, path, body=None, token=None, timeout=60):
        if method == "GET":
            if path == "/api/channels/groups/":
                return 200, self.groups
            if path == "/api/m3u/accounts/":
                return 200, [{"id": 1, "name": "provider"}]
            return 200, {"channel_groups": self.relations}
        self.writes.append((method, path, body))
        return (202 if method == "POST" else 200), None


NAMES = ["NL | A", "BE | B", "FR | C"]


class Groups(unittest.TestCase):
    def run_step(self, fake, pattern):
        boot.api = fake.api
        boot.step_groups("t", pattern)
        return fake.writes

    def test_restrict_keeps_the_provider_id_and_refreshes(self):
        writes = self.run_step(Fake(NAMES, NAMES), r"^NL \||^BE \|")
        self.assertEqual(writes[0][2]["group_settings"], [{
            "channel_group": 3, "enabled": False, "auto_channel_sync": False, "auto_sync_channel_start": None,
            "auto_sync_channel_end": None, "custom_properties": {"xc_id": 30}}])
        self.assertEqual(writes[1][2], {"auto_enable_new_groups_live": False})
        self.assertEqual(writes[2][:2], ("POST", "/api/m3u/refresh/1/"))

    def test_all_brings_back_what_was_off(self):
        writes = self.run_step(Fake(NAMES, ["NL | A"]), ".*")
        self.assertEqual([(c["channel_group"], c["enabled"]) for c in writes[0][2]["group_settings"]],
                         [(2, True), (3, True)])
        self.assertEqual(writes[1][2], {"auto_enable_new_groups_live": True})

    def test_first_matching_line_gives_the_channel_number(self):
        writes = self.run_step(Fake(NAMES, NAMES), "1=^BE \\|\n500=^(NL|BE) \\|")
        got = {c["channel_group"]: (c["enabled"], c["auto_sync_channel_start"]) for c in writes[0][2]["group_settings"]}
        self.assertEqual(got, {1: (True, 500), 2: (True, 1), 3: (False, None)})

    def test_nothing_to_change_writes_nothing(self):
        self.assertEqual(self.run_step(Fake(NAMES, NAMES), ".*"), [])
        self.assertEqual(self.run_step(Fake(NAMES, NAMES), ""), [])

    def test_a_pattern_that_matches_nothing_changes_nothing(self):
        fake = Fake(NAMES, NAMES)
        with self.assertRaises(boot.StepError):
            self.run_step(fake, "^XX")
        self.assertEqual(fake.writes, [])


class ProviderRefresh(unittest.TestCase):
    ENV = {"PROVIDER_SERVER_URL": "http://provider.test", "PROVIDER_USERNAME": "u",
           "PROVIDER_PASSWORD": "p", "PROVIDER_MAX_STREAMS": "1"}

    def intervals(self, extra):
        sent = {}

        def upsert(token, path, name, desired, keys, step):
            sent[path] = (desired["refresh_interval"], "refresh_interval" in keys)
            return 2

        def api(*args, **kwargs):
            return 200, {"account_type": "XC", "max_streams": 1, "profiles": [{"is_default": True, "max_streams": 1}]}

        with mock.patch.dict(os.environ, {**self.ENV, **extra}, clear=True), \
                mock.patch.object(boot, "upsert", upsert), mock.patch.object(boot, "api", api), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(boot.step_provider("t"))
        return sent

    def test_list_refresh_can_be_switched_off_while_the_guide_keeps_refreshing(self):
        sent = self.intervals({"PROVIDER_REFRESH_HOURS": "0"})
        self.assertEqual(sent["/api/m3u/accounts/"], (0, True))
        self.assertEqual(sent["/api/epg/sources/"], (24, True))

    def test_default_stays_daily(self):
        self.assertEqual(self.intervals({})["/api/m3u/accounts/"], (24, True))


if __name__ == "__main__":
    unittest.main()
