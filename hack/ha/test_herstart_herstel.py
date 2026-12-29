#!/usr/bin/env python3
"""Guards hack/ha/herstart_herstel.yaml (tsk-2026-12-27-105). Needs pyyaml.

Run: python3 hack/ha/test_herstart_herstel.py
A small walk through the actions with stubbed states: the loop guard, not HA itself (that is the twin's job).
"""
import pathlib
import unittest

import yaml

DOC = yaml.safe_load((pathlib.Path(__file__).resolve().parent / "herstart_herstel.yaml").read_text())
MAIN, BACK = DOC["automation"]
GW = "binary_sensor.woonkamer_opentherm_thermostaat_centrale_verwarming_1"
FLAG = "input_boolean.herstart_herstel_opentherm"


def holds(cond, states):
    want = cond["state"] if isinstance(cond["state"], list) else [cond["state"]]
    return states.get(cond["entity_id"]) in want


def boot(states, comes_back_on_reload=False, *, platform="homeassistant"):
    """Run the main automation and return service calls. None means no trigger."""
    calls = []
    for step in MAIN["actions"]:
        if step.get("condition") == "template":
            if platform != "homeassistant":
                return calls
        elif "repeat" in step:
            index = 1
            while holds(step["repeat"]["while"][0], states) and index <= 3:
                calls.append(step["repeat"]["sequence"][0]["action"])
                if comes_back_on_reload:
                    states[GW] = "on"
                index += 1
        elif step.get("condition") == "state":
            if not holds(step, states):
                return calls
        elif "action" in step:
            calls.append(step["action"])
            if step["action"] == "input_boolean.turn_on":
                states[FLAG] = "on"
    return calls


def back(states):
    if all(holds(c, states) for c in BACK["conditions"]):
        states[FLAG] = "off"


class Recovery(unittest.TestCase):
    def test_only_startup_can_run_recovery(self):
        self.assertEqual(MAIN["actions"][0], {
            "condition": "template",
            "value_template": "{{ trigger is defined and trigger.platform == 'homeassistant' }}",
        })
        for platform in (None, "state"):
            self.assertEqual(boot({GW: "unavailable", FLAG: "off"}, platform=platform), [], platform)
        self.assertIn("homeassistant.restart", boot({GW: "unavailable", FLAG: "off"}, platform="homeassistant"))

    def test_at_most_one_restart(self):
        states = {GW: "unavailable", FLAG: "off"}
        first = boot(states)
        self.assertEqual(first, ["homeassistant.reload_config_entry"] * 3
                         + ["input_boolean.turn_on", "homeassistant.restart"])
        for _ in range(3):  # later starts, gateway still gone
            back(states)
            self.assertEqual(boot(states), ["homeassistant.reload_config_entry"] * 3)

    def test_flag_clears_only_when_the_gateway_is_back(self):
        for gone in ("unavailable", "unknown", None):
            states = {GW: gone, FLAG: "on"}
            back(states)
            self.assertEqual(states[FLAG], "on", gone)
        for here in ("on", "off"):
            states = {GW: here, FLAG: "on"}
            back(states)
            self.assertEqual(states[FLAG], "off", here)

    def test_no_restart_when_a_reload_helps_or_nothing_is_wrong(self):
        self.assertEqual(boot({GW: "unavailable", FLAG: "off"}, comes_back_on_reload=True),
                         ["homeassistant.reload_config_entry"])
        for state in ("on", "off", None):
            self.assertEqual(boot({GW: state, FLAG: "off"}), [])

    def test_shape(self):
        self.assertNotIn("initial", DOC["input_boolean"]["herstart_herstel_opentherm"])
        self.assertEqual(MAIN["triggers"], [{"trigger": "homeassistant", "event": "start"}])
        text = yaml.safe_dump(DOC)
        for bad in ("climate.", "notify.", "persistent_notification", "number.set_value"):
            self.assertNotIn(bad, text)


if __name__ == "__main__":
    unittest.main()
