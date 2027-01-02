#!/usr/bin/env python3
"""Offline guards for tsk-2026-10-06-001. Needs pyyaml and jinja2.

Run: python3 hack/ha/test_witgoed_meldingen.py
Walk the YAML actions with stubbed HA functions and services.
"""
import ast
import datetime as dt
import pathlib
import re
import unittest
from urllib.parse import quote

import jinja2.sandbox
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "kubernetes/main/components/ha-witgoed/witgoed_meldingen.pakket").read_text()
DOC = yaml.safe_load(SOURCE)
REGISTER, SPEAK = DOC["automation"]
SCRIPT = DOC["script"]["witgoed_omroep"]["sequence"]
DISH, WASH, DRY = RECORDS = ["input_text.witgoed_klaar_" + name
                             for name in ("vaatwasser", "wasmachine", "droger")]
OFF = "input_boolean.witgoed_meldingen_uit"
PROOF = "input_boolean.witgoed_meldingen_proef"
HOME = "zone.home"
ROOMS = "input_text.witgoed_kamerspeakers"
KIND_A, KIND_B = "person.kind_a", "person.kind_b"
BASE = ["media_player.keuken", "media_player.woonkamer"]
ROOM_A, ROOM_B = "media_player.slaapkamer_a", "media_player.slaapkamer_b"
PLAY = "media_player.play_media"
CALL = "script.witgoed_omroep"
WRITE = "input_text.set_value"
NOW = int(dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc).timestamp())
FIRST = f"{NOW}|0|0"


def walk(steps, states, time="12:00", **ctx):
    clock = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).replace(
        hour=int(time[:2]), minute=int(time[3:]))
    env = jinja2.sandbox.ImmutableSandboxedEnvironment(undefined=jinja2.StrictUndefined)
    env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    env.tests["is_state"] = lambda e, v: states.get(e, "unknown") == v
    env.globals.update(now=lambda: clock, states=lambda e: states.get(e, "unknown"),
                       is_state=env.tests["is_state"])
    calls = []

    def render(value):
        if not isinstance(value, str) or "{" not in value:
            return value
        out = env.from_string(value).render(**ctx).strip()
        try:
            return ast.literal_eval(out)
        except (ValueError, SyntaxError):
            return out

    def passes(step):
        assert step["condition"] == "template"
        return render(step["value_template"]) is True

    def run(sequence):
        for step in sequence:
            if "condition" in step:
                if not passes(step):
                    return
            elif "variables" in step:
                for key, value in step["variables"].items():
                    ctx[key] = render(value)
            elif "if" in step:
                branch = "then" if all(map(passes, step["if"])) else "else"
                run(step.get(branch, []))
            elif "repeat" in step:
                for item in render(step["repeat"]["for_each"]):
                    ctx["repeat"] = {"item": item}
                    run(step["repeat"]["sequence"])
            else:
                action = step["action"]
                target = render(step.get("target", {}).get("entity_id"))
                data = {k: render(v) for k, v in step["data"].items()}
                calls.append((action, target, data))
                if action == WRITE:
                    for e in target if isinstance(target, list) else [target]:
                        states[e] = data["value"]

    run(steps)
    return calls


class Meldingen(unittest.TestCase):
    def setUp(self):
        self.states = {OFF: "off", PROOF: "off", HOME: "1", DISH: FIRST,
                       **dict.fromkeys(BASE + [ROOM_A, ROOM_B], "idle")}

    def speak(self, time="12:00"):
        return walk(SPEAK["actions"], self.states, time)

    def script(self, time="12:00"):
        return walk(SCRIPT, self.states, time, tekst="Klaar & droog?")

    def test_package_has_no_empty_mappings(self):
        seen = set()

        def check(node, path):
            if not isinstance(node, (dict, list)) or id(node) in seen:
                return
            seen.add(id(node))
            if isinstance(node, dict):
                self.assertTrue(node, f"Empty mapping at {path}")
                for key, value in node.items():
                    check(value, f"{path}.{key}")
            else:
                for index, value in enumerate(node):
                    check(value, f"{path}[{index}]")

        check(DOC, "package")

    def test_windows(self):
        for time, allowed in [("06:59", False), ("07:00", True), ("22:57", True),
                              ("22:58", False), ("23:30", False)]:
            with self.subTest(time=time):
                self.states[DISH] = f"{NOW - 21600}|0|0"
                self.assertEqual([a for a, _, _ in self.speak(time)], [WRITE, CALL] if allowed else [])
                self.assertEqual([a for a, _, _ in self.script(time)], [PLAY] if allowed else [])

    def test_private_configuration(self):
        self.assertEqual(re.findall(r"person[.]\w+", SOURCE), [KIND_A])
        helper = DOC["input_text"]["witgoed_kamerspeakers"]
        self.assertEqual(helper["max"], 255)
        self.assertNotIn("initial", helper)

    def test_invalid_pairs(self):
        self.states.update({KIND_A: "home", "sensor.kind_a": "home", "light.a": "on",
                            "media_player.bad-id": "idle"})
        for value in ("", "unknown", "unavailable", "broken,,=,",
                      f"sensor.kind_a={ROOM_A},{KIND_A}=light.a",
                      f"{KIND_A}={ROOM_A}=extra,{KIND_A}=media_player.bad-id",
                      f"{KIND_A}=media_player.missing"):
            with self.subTest(value=value):
                self.states[ROOMS] = value
                self.assertEqual(self.script()[0][1], BASE)
        self.states[ROOMS] = f"broken, {KIND_A} = {ROOM_B},,"
        self.assertEqual(self.script()[0][1], BASE + [ROOM_B])

    def test_speakers(self):
        self.states[ROOMS] = f"{KIND_A}={ROOM_A},{KIND_B}={ROOM_B}"
        self.states[KIND_A] = self.states[KIND_B] = "home"
        for time, extra in [("08:59", []), ("09:00", [ROOM_A, ROOM_B]), ("20:59", [ROOM_A, ROOM_B]), ("21:00", [])]:
            self.assertEqual(self.script(time)[0][1], BASE + extra)
        for person, other in [(KIND_A, ROOM_B), (KIND_B, ROOM_A)]:
            self.states[person] = "away"
            self.assertEqual(self.script()[0][1], BASE + [other])
            self.states[person] = "home"
        self.states.update(dict.fromkeys(BASE + [ROOM_A], "unavailable"))
        self.assertEqual(self.script()[0][1], [ROOM_B])
        self.states[ROOM_B] = "unavailable"
        self.assertEqual(self.script(), [])

    def test_sound_guard_and_proof(self):
        self.assertEqual(SOURCE.count(PLAY), 1)
        self.assertEqual(SCRIPT[0]["condition"], "template")
        self.assertTrue(SCRIPT[-1]["else"][0]["continue_on_error"])
        self.assertEqual(self.script(), [(PLAY, BASE, {
            "media_content_type": "music", "announce": True, "extra": {"volume": 25},
            "media_content_id": "media-source://tts/tts.home_assistant_cloud?message="
                                + quote("Klaar & droog?") + "&language=nl-NL"})])
        self.states[PROOF] = "on"
        (action, _, data), = self.script()
        self.assertEqual(action, "logbook.log")
        for part in BASE + ["Klaar & droog?"]:
            self.assertIn(part, data["message"])

    def test_join_and_write_first(self):
        self.states.update(dict.fromkeys(RECORDS, FIRST))
        calls = self.speak()
        self.assertEqual(calls[:-1], [(WRITE, e, {"value": f"{NOW}|1|{NOW}"}) for e in RECORDS])
        self.assertEqual(calls[-1], (CALL, None, {"tekst":
            "De vaatwasser is klaar. Wil iemand hem uitruimen? "
            "De wasmachine is klaar. Wil iemand de was in de droger doen of ophangen? "
            "De droger is klaar. Wil iemand de was eruit halen?"}))
        self.assertEqual(self.speak(), [])

    def test_repeat(self):
        self.states.update(dict.fromkeys(RECORDS, f"{NOW-3600}|1|{NOW-2699}"))
        self.assertEqual(self.speak(), [])
        self.states.update(dict.fromkeys(RECORDS, f"{NOW-3600}|1|{NOW-2700}"))
        self.assertEqual(self.speak(), [
            (WRITE, DISH, {"value": f"{NOW-3600}|2|{NOW}"}),
            (CALL, None, {"tekst": "De vaatwasser is nog niet uitgeruimd. Wil iemand dat even doen?"})])
        self.assertEqual(self.speak("13:00"), [])

    def test_cleanup_even_when_disabled(self):
        self.states.update({OFF: "on", DISH: f"{NOW-86401}|0|0", WASH: f"{NOW}|x|0", DRY: ""})
        self.assertEqual(self.speak(), [(WRITE, [DISH], {"value": ""})])
        self.assertEqual(self.states[DISH], "")
        self.states[OFF] = "off"
        self.assertEqual(self.speak(), [])

    def test_pending(self):
        for count in ("0", "unknown", "unavailable", "invalid"):
            with self.subTest(count=count):
                self.states[HOME] = count
                self.assertEqual(self.speak(), [])
        self.states.update({OFF: "on", HOME: "2"})
        self.assertEqual(self.speak(), [])
        self.assertEqual(self.states[DISH], FIRST)
        self.states[OFF] = "off"
        self.assertEqual(self.speak()[-1][0], CALL)

    def test_pending_until_either_base_speaker_returns(self):
        self.states[KIND_A] = "home"
        for speaker in BASE:
            with self.subTest(speaker=speaker):
                self.states[DISH] = FIRST
                self.states.update(dict.fromkeys(BASE, "unavailable"))
                self.assertEqual(self.speak(), [])
                self.assertEqual(self.states[DISH], FIRST)
                self.states[speaker] = "idle"
                self.assertEqual([a for a, _, _ in self.speak()], [WRITE, CALL])

    def test_reconnect_clears(self):
        clears = [t for t in REGISTER["triggers"] if t["id"] in ("vaat_weg", "was_weg")]
        self.assertCountEqual([(t["id"], t["to"]) for t in clears],
                              [("vaat_weg", "open"), ("vaat_weg", "closed"),
                               ("vaat_weg", "run"), ("was_weg", "active")])
        for trigger in clears:
            self.assertNotIn("not_from", trigger)

    def test_dishwasher_close_requires_open_door(self):
        self.assertIn({"trigger": "state", "entity_id": "sensor.vaatwasser_deur",
                       "from": "open", "to": "closed", "id": "vaat_weg"}, REGISTER["triggers"])

    def test_first_button_press(self):
        button, = [t for t in REGISTER["triggers"] if t["entity_id"] == "input_button.witgoed_uitgeruimd"]
        self.assertEqual(button["not_from"], ["unavailable"])
        self.assertCountEqual(button["not_to"], ["unavailable", "unknown"])

    def test_registration(self):
        triggers = REGISTER["triggers"]
        self.assertEqual(len(triggers), 9)
        for trigger, targets in zip(triggers, [[DISH], [WASH], [DRY], [DISH], [DISH],
                                               [DISH], [WASH], [DRY, WASH], RECORDS]):
            self.assertEqual(trigger["trigger"], "state")
            if trigger["id"] in ("vaatwasser", "wasmachine", "droger", "droger_start"):
                self.assertCountEqual(trigger["not_from"], ["unknown", "unavailable"])

            def fire():
                return walk(REGISTER["actions"], self.states, trigger=trigger)

            self.states.update(dict.fromkeys(RECORDS, FIRST))
            self.states[OFF] = "on"
            if trigger.get("to") in ("finish", "finished"):
                e, = targets
                self.states[e] = ""
                self.assertEqual(fire(), [])
                self.states[OFF] = "off"
                self.states[e] = f"{NOW-7199}|1|{NOW}"
                self.assertEqual(fire(), [])
                self.states[e] = f"{NOW-7200}|1|{NOW}"
                self.assertEqual(fire(), [(WRITE, e, {"value": FIRST})])
            else:
                fire()
                self.assertEqual({e for e in RECORDS if self.states[e] == ""}, set(targets))


if __name__ == "__main__":
    unittest.main()
