#!/usr/bin/env python3
"""Check HA update metrics and alerts (tsk-2026-11-22-120). Needs pyyaml."""
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import re
import unittest
from unittest.mock import patch

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/home-automation/ha-config-entry-exporter/app"
SPEC = importlib.util.spec_from_file_location("exporter", APP / "scripts/exporter.py")
exporter = importlib.util.module_from_spec(SPEC)
with patch.dict(os.environ, HA_TOKEN="test"):
    SPEC.loader.exec_module(exporter)


def response(data):
    return io.BytesIO(json.dumps(data).encode())


class UpdateWatch(unittest.TestCase):
    def test_states(self):
        attrs = {"friendly_name": "private", "installed_version": "private", "latest_version": "private"}
        states = [{"entity_id": "update." + state, "state": state, "attributes": attrs}
                  for state in ("on", "off", "unknown", "unavailable", "other")]
        states += [{"entity_id": "sensor.team_modules", "state": state, "attributes": {"gestopt": True}}
                   for state in ("unknown", "unavailable")]
        states.append({"entity_id": "sensor.team_other", "state": "on"})
        with patch.object(exporter, "get", return_value=states):
            lines = exporter.poll_updates().splitlines()
        self.assertNotIn("private", "\n".join(lines))
        self.assertEqual([line for line in lines if not line.startswith("#")], [
            'ha_update_pending{entity="update.on"} 1',
            'ha_update_pending{entity="update.off"} 0'])

    def test_gestopt(self):
        for entity in ("sensor.team_modules", "sensor.team_speakerfirmware"):
            for value, expected in [(True, 1), ("True", 1), ("true", 1), (False, 0), ("false", 0),
                                    ("TRUE", 0), (1, 0), (None, 0)]:
                with self.subTest(entity=entity, value=value):
                    item = {"entity_id": entity, "state": "idle"}
                    if value is not None:
                        item["attributes"] = {"gestopt": value}
                    with patch.object(exporter, "get", return_value=[item]):
                        self.assertIn('ha_team_job_blocked{entity="%s"} %d' % (entity, expected),
                                      exporter.poll_updates().splitlines())

    def test_independent_polls(self):
        entry = {"domain": "test", "entry_id": "id", "state": "loaded"}
        update = {"entity_id": "update.poll_success", "state": "on"}
        replies = [response([entry]), response([update]),
                   response([]), OSError(),
                   OSError(), response([dict(update, state="off")])]
        scrapes = []

        def sleep(interval):
            scrapes.append(exporter.body.splitlines())
            if len(scrapes) == 3:
                raise StopIteration

        with patch.object(exporter.urllib.request, "urlopen", side_effect=replies) as urlopen, \
                patch.object(exporter.time, "sleep", sleep), patch.object(exporter, "exceptions", return_value=[]), \
                patch("builtins.print"), self.assertRaises(StopIteration):
            exporter.loop()
        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([r.full_url for r in requests],
                         [exporter.HA + "/api/config/config_entries/entry", exporter.HA + "/api/states"] * 3)
        for req in requests:
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.get_header("Authorization"), "Bearer test")
        for lines, (entries, pending, ok, update_ok) in zip(scrapes, [(1, 1, 1, 1), (0, 1, 1, 0), (0, 0, 0, 1)]):
            self.assertIn("ha_config_entries_enabled %d" % entries, lines)
            self.assertIn('ha_update_pending{entity="update.poll_success"} %d' % pending, lines)
            for name, value in [("ha_config_entry_poll_success", ok), ("ha_update_poll_success", update_ok)]:
                self.assertEqual([l for l in lines if l.startswith(name)], ["%s %d" % (name, value)])

    def test_rules(self):
        groups = yaml.safe_load((APP / "prometheusrule.yaml").read_text())["spec"]["groups"]
        group = next(g for g in groups if g["name"] == "ha-updates")
        rules = {r["alert"]: r for r in group["rules"]}
        self.assertEqual(set(rules), {"HAUpdatePendingTooLong", "HATeamJobBlocked", "HAUpdatePollFailing"})
        for rule in rules.values():
            self.assertEqual(rule["for"], "1h")
            self.assertEqual(rule["labels"]["severity"], "warning")
        expr = rules["HAUpdatePendingTooLong"]["expr"]
        pattern = re.search(r'entity!~"([^"]+)"', expr).group(1)
        for entity in ("update.0xa4c138909e11e8e9", "update.localthings_vastgepind",
                       "update.smartthings_local_vastgepind"):
            self.assertTrue(re.fullmatch(pattern, entity))
        self.assertFalse(re.fullmatch(pattern, "update.other"))
        self.assertEqual(" ".join(expr.split()), (
            f'min_over_time(max by (entity) (ha_update_pending{{entity!~"{pattern}"}})[5d:]) == 1 '
            'and max by (entity) (max_over_time(ha_update_pending[1h] offset 5d)) == 1'
        ))
        self.assertEqual(rules["HATeamJobBlocked"]["expr"], "max by (entity) (ha_team_job_blocked) == 1")

    def test_reload_exporter_scripts(self):
        deployment = yaml.safe_load((APP / "deployment.yaml").read_text())
        annotations = deployment["spec"]["template"]["metadata"]["annotations"]
        self.assertEqual(annotations["vdhinfra/script-sha256"],
                         hashlib.sha256((APP / "scripts/exporter.py").read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
