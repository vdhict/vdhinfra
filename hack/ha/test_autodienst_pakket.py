#!/usr/bin/env python3
"""Test het vertrek met PyYAML en Jinja2.

python3 hack/ha/test_autodienst_pakket.py
"""
import datetime as dt
import pathlib
import unittest

import jinja2.sandbox
import yaml


class PakketLoader(yaml.SafeLoader):
    pass


PakketLoader.add_constructor("!env_var", PakketLoader.construct_scalar)
ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/home-automation/home-assistant/app"
DOC = yaml.load((APP / "gezinsbord/autodienst.pakket").read_text(), Loader=PakketLoader)
AUTO = next(a for a in DOC["automation"] if a["id"] == "autodienst_vertrek")
VERTREK = "2026-12-28 08:00:00"
ZONE = dt.timezone(dt.timedelta(hours=1))


def as_datetime(waarde, standaard):
    try:
        return dt.datetime.fromisoformat(waarde)
    except ValueError:
        return standaard


def start(nu="07:50:00", vertrek=VERTREK, aan="on", thuis="on", gedaan="unknown"):
    states = {
        "input_datetime.auto_vertrek_om": vertrek,
        "input_datetime.auto_vertrek_gedaan": gedaan,
        "input_boolean.auto_vertrek_voorverwarmen": aan,
        "binary_sensor.auto_thuis": thuis,
    }
    env = jinja2.sandbox.ImmutableSandboxedEnvironment()
    env.globals.update(
        states=states.__getitem__,
        is_state=lambda e, v: states[e] == v,
        now=lambda: dt.datetime.fromisoformat("2026-12-28 " + nu).replace(tzinfo=ZONE),
        timedelta=dt.timedelta,
        as_datetime=as_datetime,
    )
    env.filters["as_local"] = lambda t: t.replace(tzinfo=ZONE)
    trigger, = AUTO["triggers"]
    return env.from_string(trigger["value_template"]).render().strip() == "True"


class Vertrek(unittest.TestCase):
    def test_vertrekhelper(self):
        self.assertEqual(
            DOC["input_datetime"]["auto_vertrek_om"],
            {"name": "Auto vertrek om", "has_date": True, "has_time": True},
        )

    def test_venster(self):
        self.assertFalse(start("07:39:59"))
        self.assertTrue(start("07:40:00"))
        self.assertTrue(start())
        self.assertTrue(start("07:59:59"))
        self.assertFalse(start("08:00:00"))
        self.assertFalse(start("08:00:01"))

    def test_datum(self):
        for vertrek in ("2000-01-01 00:00:00", "unknown", "2026-12-27 08:00:00", "2026-12-29 08:00:00"):
            with self.subTest(vertrek=vertrek):
                self.assertFalse(start(vertrek=vertrek))

    def test_vertrektijd(self):
        self.assertFalse(start("04:50:00", "2026-12-28 04:59:00"))
        self.assertTrue(start("04:50:00", "2026-12-28 05:00:00"))
        self.assertTrue(start("21:50:00", "2026-12-28 22:00:00"))
        self.assertFalse(start("21:50:00", "2026-12-28 22:01:00"))

    def test_schakelaar_en_thuis(self):
        self.assertFalse(start(aan="off"))
        for thuis in ("off", "unknown", "unavailable"):
            with self.subTest(thuis=thuis):
                self.assertFalse(start(thuis=thuis))

    def test_een_keer_per_vertrek(self):
        self.assertFalse(start(gedaan=VERTREK))
        self.assertTrue(start(gedaan=VERTREK, vertrek="2026-12-28 08:05:00"))

    def test_actievolgorde(self):
        self.assertEqual(AUTO["mode"], "single")
        self.assertEqual(AUTO["triggers"][0]["trigger"], "template")
        markeer, ververs, wacht, lees, thuis, aan, verwarm = AUTO["actions"]
        self.assertEqual(markeer["action"], "input_datetime.set_datetime")
        self.assertEqual(markeer["target"], {"entity_id": "input_datetime.auto_vertrek_gedaan"})
        env = jinja2.sandbox.ImmutableSandboxedEnvironment()
        waarde = env.from_string(markeer["data"]["datetime"])
        self.assertEqual(waarde.render(states={"input_datetime.auto_vertrek_om": VERTREK}.__getitem__), VERTREK)
        self.assertEqual(ververs, {"action": "rest_command.autodienst_ververs", "continue_on_error": True})
        self.assertEqual(wacht, {"delay": "00:01:30"})
        self.assertEqual(lees, {
            "action": "homeassistant.update_entity",
            "target": {"entity_id": "binary_sensor.auto_thuis"},
            "continue_on_error": True,
        })
        self.assertEqual(thuis, {"condition": "state", "entity_id": "binary_sensor.auto_thuis", "state": "on"})
        self.assertEqual(aan, {
            "condition": "state",
            "entity_id": "input_boolean.auto_vertrek_voorverwarmen",
            "state": "on",
        })
        self.assertEqual(verwarm, {"action": "script.auto_voorverwarmen"})

    def test_voorverwarmen_na_verversen(self):
        self.assertTrue(start(thuis="on", aan="on"))

        def verwarmt(thuis, aan):
            states = {"binary_sensor.auto_thuis": "on", "input_boolean.auto_vertrek_voorverwarmen": "on"}
            for stap in AUTO["actions"]:
                if stap.get("action") == "homeassistant.update_entity":
                    states["binary_sensor.auto_thuis"] = thuis
                    states["input_boolean.auto_vertrek_voorverwarmen"] = aan
                elif stap.get("condition") == "state" and states[stap["entity_id"]] != stap["state"]:
                    return False
                elif stap.get("action") == "script.auto_voorverwarmen":
                    return True
            return False

        self.assertTrue(verwarmt("on", "on"))
        for status in ("off", "unknown", "unavailable"):
            with self.subTest(status=status):
                self.assertFalse(verwarmt(status, "on"))
                self.assertFalse(verwarmt("on", status))

    def test_geen_meldingen(self):
        self.assertNotIn("notify.", yaml.safe_dump(DOC))


if __name__ == "__main__":
    unittest.main()
