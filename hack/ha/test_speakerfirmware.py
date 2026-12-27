#!/usr/bin/env python3
"""Guards hack/ha/team_speakerfirmware.yaml (tsk-2026-11-22-120). Needs pyyaml and jinja2.

Run: python3 hack/ha/test_speakerfirmware.py
The Jinja here is stock Jinja with stubbed HA functions: it checks the logic, not HA itself (that is the twin's job).
"""
import ast
import datetime as dt
import pathlib
import re
import unittest

import jinja2
import jinja2.sandbox
import yaml

HERE = pathlib.Path(__file__).resolve().parent
DOC = yaml.safe_load((HERE / "team_speakerfirmware.yaml").read_text())
AUTO = DOC["automation"][0]
ACT = AUTO["actions"]
TPL = DOC["template"][0]
ALLOW = TPL["variables"]["speakers"]
SENSOR = "sensor.team_speakerfirmware"
EXPECTED = {f"update.sonos_{n}_firmware" for n in (
    "achtertuin", "play_1", "surround_linksachter", "surround_rechtsachter", "sub", "eetkamer",
    "bartafel", "arc_ultra")}
NOW = 1_800_000_000
OLD = NOW - 3 * 86400


def ups_feed():
    src = (HERE.parent / "ops" / "chg-2026-11-22-010-ha-updates.sh").read_text()
    return re.search(r"^UPS_FEED=\(([^)]*)\)", src, re.M).group(1).split()


def render(src, states, **ctx):
    env = jinja2.sandbox.ImmutableSandboxedEnvironment()
    get = lambda e: states.get(e, ("unknown", {}))
    env.globals.update(
        state_attr=lambda e, a: get(e)[1].get(a),
        is_state=lambda e, v: get(e)[0] == v,
        now=lambda: dt.datetime.fromtimestamp(NOW, dt.timezone.utc),
        integration_entities=lambda _d: [e for e in states if e.startswith(("media_player.", "switch."))],
    )
    env.filters["states"] = lambda e: get(e)[0]
    env.tests["match"] = lambda v, p: re.match(p, v) is not None
    env.tests["mapping"] = lambda v: isinstance(v, dict)
    out = env.from_string(src).render(**ctx).strip()
    try:
        return ast.literal_eval(out)
    except (ValueError, SyntaxError):
        return out


def world(entity="update.sonos_bartafel_firmware", since=OLD, last=None, player="idle", **over):
    states = {
        "media_player.woonkamer": (player, {}),
        entity: ("on", {"latest_version": "2.2.2", "installed_version": "2.1.1", "in_progress": False}),
        entity.replace("update.", "switch.").replace("_firmware", ""): ("on", {}),
        SENSOR: ("x", {"gezien": {entity: {"versie": "2.2.2", "sinds": since}}, "laatste": last or {}}),
    }
    states.update(over)
    return states


def chosen(states, platform="time"):
    """Walk the actions up to the first write; return the target, or None when a gate stops the run."""
    ctx = {"trigger": {"platform": platform}}
    for step in ACT:
        if "event" in step:
            return ctx["doel"]
        if step.get("condition") == "template":
            if render(step["value_template"], states, **ctx) not in (True, "True"):
                return None
        elif "variables" in step:
            for key, val in step["variables"].items():
                ctx[key] = render(val, states, **ctx) if isinstance(val, str) else val
    raise AssertionError("no write step found")


class AllowList(unittest.TestCase):
    def test_exact_list(self):
        self.assertEqual(set(ALLOW), EXPECTED)
        self.assertEqual(len(ALLOW), len(EXPECTED))
        self.assertEqual(ACT[1]["variables"]["toegestaan"], ALLOW)

    def test_never_ups_kitchen_or_other(self):
        ups = ups_feed()
        self.assertTrue(ups)
        for bad in ups + ["update.sonos_keuken_firmware", "update.verlichting_schuur_firmware"]:
            self.assertNotIn(bad, ALLOW)
        text = (HERE / "team_speakerfirmware.yaml").read_text().lower()
        for bad in ups:
            self.assertNotIn(bad.split("0x")[-1].lower(), text)


class Shape(unittest.TestCase):
    def test_time_trigger_only_at_night(self):
        self.assertEqual(AUTO["triggers"], [{"trigger": "time", "at": "01:10:00"}])
        self.assertNotIn("conditions", AUTO)
        self.assertEqual(AUTO["mode"], "single")
        window = [s for s in ACT if s.get("condition") == "time"]
        self.assertEqual(window, [{"condition": "time", "after": "01:00:00", "before": "02:30:00"}])
        self.assertLess(ACT.index(window[0]), next(i for i, s in enumerate(ACT) if "event" in s))

    def test_one_write_and_no_caller_input(self):
        calls = [s for s in ACT if "action" in s]
        self.assertEqual([c["action"] for c in calls], ["update.install"])
        self.assertEqual(calls[0]["target"], {"entity_id": "{{ doel }}"})
        self.assertNotIn("data", calls[0])
        self.assertNotIn("trigger.", yaml.safe_dump(ACT[1:]))  # the first gate is the only use

    def test_waits_stop_on_timeout(self):
        waits = [s for s in ACT if "wait_template" in s]
        self.assertEqual([w["continue_on_timeout"] for w in waits], [False, False])
        events = [s["event_data"]["ok"] for s in ACT if "event" in s]
        self.assertEqual(events, [False, True])


class Gates(unittest.TestCase):
    T = "update.sonos_bartafel_firmware"

    def test_happy(self):
        self.assertEqual(chosen(world()), self.T)

    def test_manual_start_stops_at_the_first_gate(self):
        self.assertEqual(ACT[0]["condition"], "template")
        for platform in (None, "event", "webhook"):
            self.assertIsNone(chosen(world(), platform=platform), platform)
        self.assertIn(render(ACT[0]["value_template"], {}), (False, "False"))  # no trigger at all

    def test_too_young(self):
        self.assertIsNone(chosen(world(since=NOW - 172799)))

    def test_newer_version_not_yet_seen(self):
        self.assertIsNone(chosen(world(**{self.T: ("on", {"latest_version": "2.3.0", "in_progress": False})})))

    def test_playing(self):
        self.assertIsNone(chosen(world(player="playing")))

    def test_sonos_gone(self):
        self.assertIsNone(chosen(world(player="unavailable")))

    def test_plug_off(self):
        self.assertIsNone(chosen(world(**{"switch.sonos_bartafel": ("off", {})})))

    def test_no_memory(self):
        self.assertIsNone(chosen(world(**{SENSOR: ("unknown", {})})))

    def test_one_per_night(self):
        self.assertIsNone(chosen(world(last={"entity": "update.sonos_sub_firmware", "ok": True, "sinds": NOW - 600},
                                       **{"update.sonos_sub_firmware": ("off", {})})))

    def test_failure_blocks_until_fixed(self):
        last = {"entity": "update.sonos_sub_firmware", "ok": False, "sinds": OLD}
        for state in ("on", "unavailable"):
            self.assertIsNone(chosen(world(last=last, **{"update.sonos_sub_firmware": (state, {})})))
        self.assertEqual(chosen(world(last=last, **{"update.sonos_sub_firmware": ("off", {})})), self.T)

    def test_outside_list(self):
        for e in ["update.sonos_keuken_firmware", "update.verlichting_schuur_firmware"] + ups_feed():
            self.assertIsNone(chosen(world(entity=e)), e)


class Memory(unittest.TestCase):
    T = "update.sonos_sub_firmware"

    def seen(self, latest, old):
        states = {self.T: ("on", {"latest_version": latest})}
        this = type("This", (), {"attributes": {"gezien": old}})()
        return render(TPL["sensor"][0]["attributes"]["gezien"], states, speakers=ALLOW, this=this)

    def test_keeps_age_and_resets_on_new_version(self):
        old = {self.T: {"versie": "2.2.2", "sinds": OLD}}
        self.assertEqual(self.seen("2.2.2", old), old)
        self.assertEqual(self.seen(None, old), old)
        self.assertEqual(self.seen("2.3.0", old)[self.T], {"versie": "2.3.0", "sinds": NOW})

    def attr(self, name, old, user=None, kind="record", states=None, **data):
        event = {"data": data, "context": {"user_id": user}}
        this = type("This", (), {"attributes": {"laatste": old}})()
        return render(TPL["sensor"][0]["attributes"][name], states or {}, this=this,
                      trigger={"id": kind, "event": event})

    def test_record_only_without_a_user(self):
        old = {"entity": self.T, "versie": "2.2.2", "ok": False, "sinds": OLD}
        new = {"entity": self.T, "versie": "2.2.2", "ok": True}
        self.assertEqual(self.attr("laatste", old, **new), {**new, "sinds": NOW})
        self.assertEqual(self.attr("laatste", old, user="abc", **new), old)
        self.assertEqual(self.attr("laatste", old, user="abc", entity="x", versie=None, ok="rommel"), old)
        self.assertEqual(self.attr("laatste", old, kind="tick"), old)

    def test_stop_is_visible(self):
        bad = {"entity": self.T, "ok": False, "sinds": OLD}
        self.assertIn(self.attr("gestopt", bad, states={self.T: ("on", {})}), (True, "True"))
        self.assertIn(self.attr("gestopt", bad, states={self.T: ("off", {})}), (False, "False"))
        for fine in ({}, {**bad, "ok": True}):
            self.assertIn(self.attr("gestopt", fine, states={self.T: ("on", {})}), (False, "False"))


if __name__ == "__main__":
    unittest.main()
