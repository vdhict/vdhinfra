#!/usr/bin/env python3
"""Tests of the config filter. All names and values are made up."""
import contextlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import confilter  # noqa: E402

CONFIG = """\
# example
homeassistant:
  packages: !include_dir_named packages
default_config:
recorder:
  db_url: !secret psql_string
http:
  use_x_forwarded_for: true
made_up_cloud:
  account: !secret cloud_login
sensor:
  - platform: rest
    resource: https://example.invalid
  - platform: min_max
    name: coldest
    entity_ids: [sensor.a, sensor.b]
automation: !include automations.yaml
"""
AUTOMATIONS = """\
- id: 'freezer'
  alias: Freezer
  trigger:
  - platform: state
    id: irrigation
- id: 'irrigation'
  alias: Water
"""


def entry(n, domain, **kw):
    return {"entry_id": n, "domain": domain, "source": "user", "data": {"host": "h-" + n}, **kw}


def store(**data):
    return json.dumps({"version": 1, "data": data})


def fixture():
    ents = [("light.kitchen", "hue", "e1", "d1"), ("climate.room", "tado", "e2", "d2"),
            ("sensor.strange", "brand_new_thing", "e3", None), ("input_boolean.x", "input_boolean", None, None),
            ("sensor.yaml_cloud", "made_up_cloud", None, None)]
    return {
        "configuration.yaml": CONFIG,
        "automations.yaml": AUTOMATIONS,
        "scripts.yaml": "lights_off:\n  sequence: []\nopen_blinds:\n  sequence: []\n",
        "secrets.yaml": "psql_string: made-up-database-line\ncloud_login: made-up-login\nused_one: made-up-used\n",
        "packages/a.yaml": "template:\n  - sensor:\n      - name: t\n        state: !secret used_one\n"
                           "rest_command:\n  x:\n    url: https://example.invalid\nautomation:\n  - alias: hidden\n",
        "packages/b.yaml": "irrigation_thing:\n  on: true\n",
        "custom_components/unknown_hacs/__init__.py": "",
        "www/card.js": "x",
        "home-assistant_v2.db": "x",
        ".storage/core.config_entries": store(entries=[
            entry("e1", "hue"), entry("e2", "tado"), entry("e3", "brand_new_thing"),
            entry("e4", "cloud"), entry("e5", "hue", source="ignore")]),
        ".storage/core.device_registry": store(devices=[
            {"id": "d1", "config_entries": ["e1", "e2"], "primary_config_entry": "e2"},
            {"id": "d2", "config_entries": ["e2"]}], deleted_devices=[{"id": "old"}]),
        ".storage/core.entity_registry": store(entities=[
            {"entity_id": a, "platform": b, "config_entry_id": c, "device_id": d} for a, b, c, d in ents],
            deleted_entities=[]),
        ".storage/core.restore_state": json.dumps({"data": [
            {"state": {"entity_id": "light.kitchen", "state": "on", "attributes": {}}},
            {"state": {"entity_id": "climate.room", "state": "heat", "attributes": {}}}]}),
        ".storage/auth": store(users=[]),
        ".storage/made_up_cloud.session": store(x=1),
    }


KEEP = {"automations": ["freezer"], "scripts": ["lights_off"]}


def run(files, keep=KEEP):
    """Through main(), tar in and tar out. Returns (exit code, files or None, printed text, mode)."""
    with tempfile.TemporaryDirectory() as d:
        src, dst, kf = (os.path.join(d, x) for x in ("in.tar", "out.tar", "keep.json"))
        with tarfile.open(src, "w") as t:
            for n, v in files.items():
                ti = tarfile.TarInfo("./" + n)
                ti.size = len(v.encode())
                t.addfile(ti, io.BytesIO(v.encode()))
        with open(kf, "w", encoding="utf-8") as fh:
            json.dump(keep, fh)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = confilter.main(src, dst, kf)
        if not os.path.exists(dst):
            return code, None, buf.getvalue(), None
        with tarfile.open(dst) as t:
            out = {m.name: t.extractfile(m).read().decode() for m in t.getmembers()}
        return code, out, buf.getvalue(), stat.S_IMODE(os.stat(dst).st_mode)


class Filter(unittest.TestCase):
    def setUp(self):
        self.code, self.out, self.text, self.mode = run(fixture())
        self.assertEqual(self.code, 0, self.text)

    def data(self, name):
        return json.loads(self.out[".storage/" + name])["data"]

    def test_entries_unknown_and_cloud_are_dropped_not_disabled(self):
        self.assertEqual([e["domain"] for e in self.data("core.config_entries")["entries"]], ["hue", "cloud"])
        self.assertEqual(self.data("core.config_entries")["entries"][0]["data"], {"host": "h-e1"})
        for name in ("tado", "brand_new_thing", "made_up_cloud", "rest_command", "sensor.rest", "default_config"):
            self.assertIn(name, self.text)

    def test_devices_and_entities_follow(self):
        dev = self.data("core.device_registry")
        self.assertEqual([(d["id"], d["config_entries"], d["primary_config_entry"]) for d in dev["devices"]],
                         [("d1", ["e1"], "e1")])
        self.assertEqual(dev["deleted_devices"], [])
        self.assertEqual([e["entity_id"] for e in self.data("core.entity_registry")["entities"]],
                         ["light.kitchen", "input_boolean.x"])
        self.assertEqual([x["state"]["entity_id"] for x in self.data("core.restore_state")], ["light.kitchen"])

    def test_recorder_is_sqlite_once(self):
        c = self.out["configuration.yaml"]
        self.assertEqual(c.count("recorder:"), 1)
        self.assertIn("db_url: sqlite:////config/", c)
        self.assertNotIn("psql_string", c)

    def test_yaml(self):
        c = self.out["configuration.yaml"]
        self.assertIn("!include_dir_named packages", c)
        self.assertIn("platform: min_max", c)
        for gone in ("platform: rest", "made_up_cloud", "default_config"):
            self.assertNotIn(gone, c)
        self.assertIn("template:", self.out["packages/a.yaml"])
        self.assertNotIn("hidden", self.out["packages/a.yaml"])
        self.assertNotIn("packages/b.yaml", self.out)

    def test_only_listed_rules(self):
        self.assertIn("'freezer'", self.out["automations.yaml"])
        self.assertNotIn("Water", self.out["automations.yaml"])
        self.assertNotIn("open_blinds", self.out["scripts.yaml"])
        _, out, _, _ = run(fixture(), {})
        self.assertEqual((out["automations.yaml"], out["scripts.yaml"]), ("[]\n", "{}\n"))

    def test_files_secrets_and_mode(self):
        self.assertIn(".storage/auth", self.out)
        for n in (".storage/made_up_cloud.session", "home-assistant_v2.db", "custom_components/unknown_hacs/__init__.py"):
            self.assertNotIn(n, self.out)
        self.assertEqual(self.out["secrets.yaml"], "used_one: made-up-used\n")
        self.assertNotIn("made-up-", self.text)
        self.assertEqual(self.mode, 0o600)


class FailClosed(unittest.TestCase):
    def refused(self, **change):
        f = fixture()
        for k, v in change.items():
            name = {"registry": ".storage/core.entity_registry", "config": "configuration.yaml",
                    "card": "www/card.js", "lovelace": ".storage/lovelace.map"}[k]
            f[name] = v
        code, out, text, _ = run({k: v for k, v in f.items() if v is not None})
        self.assertEqual((code, out), (3, None), text)
        self.assertNotIn("made-up-", text)

    def test_missing_or_broken_file(self):
        self.refused(registry=None)
        self.refused(registry="not json")
        self.refused(registry=json.dumps({"data": {}}))

    def test_unreadable_top_level_yaml(self):
        self.refused(config="? odd\n: thing\n")

    def test_dropped_secret_in_output(self):
        self.refused(card="const x = 'made-up-login'")

    def test_postgres_left_somewhere(self):
        self.refused(lovelace=json.dumps({"data": {"x": "postgresql" + "://example.invalid/db"}}))


if __name__ == "__main__":
    unittest.main()
