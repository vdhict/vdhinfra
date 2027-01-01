#!/usr/bin/env python3
"""Run with python3 hack/ha/test_witgoed_knoppen_patch.py."""

from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from witgoed_knoppen_patch import patch


SCRIPT = Path(__file__).with_name("witgoed_knoppen_patch.py")
PACKAGE = SCRIPT.resolve().parents[2] / "kubernetes/main/components/ha-witgoed/witgoed_vaatwasser.pakket"


def dashboard():
    tile = {
        "type": "custom:mushroom-template-card",
        "entity": "sensor.vaatwasser_status",
        "card_mod": {"style": "ha-card { border: none; }"},
    }
    stack = {
        "type": "custom:vertical-stack-in-card",
        "cards": [
            {"type": "grid", "cards": [tile]},
            {"type": "conditional", "card": {"type": "entity", "entity": "sensor.other"}},
        ],
    }
    wrapper = {"type": "custom:simple-tabs", "tabs": [{"card": stack}]}
    return {"views": [
        {"path": "other", "cards": [deepcopy(stack)]},
        {"path": "keuken", "cards": [{"type": "markdown", "content": "Keuken"}, wrapper]},
    ]}


def children(config):
    return config["views"][1]["cards"][1]["tabs"][0]["card"]["cards"]


class DishwasherPatch(unittest.TestCase):
    def test_only_appends_one_card_to_kitchen_stack(self):
        original = dashboard()
        before = deepcopy(original)
        result = patch(original)
        self.assertEqual(original, before)
        self.assertIsNot(result["views"][0]["cards"], original["views"][0]["cards"])
        children(result).pop()
        self.assertEqual(result, before)

    def test_controls(self):
        cards = children(patch(dashboard()))
        conditional = cards[-1]
        self.assertEqual(conditional["type"], "conditional")
        self.assertEqual(conditional["conditions"], [{
            "condition": "state", "entity": "input_select.vaatwasser_slim_stand", "state": ["advies", "live"],
        }])
        self.assertEqual(conditional["card"]["type"], "vertical-stack")
        grid, status = conditional["card"]["cards"]
        self.assertEqual(grid["type"], "grid")
        self.assertEqual(grid["columns"], 2)
        self.assertIs(grid["square"], False)
        slim, spoed = grid["cards"]
        style = cards[0]["cards"][0]["card_mod"]
        for tile, label, icon, entity, description in (
            (slim, "Slim", "mdi:leaf", "input_button.vaatwasser_slim", "Goedkoopste tijd"),
            (spoed, "Spoed", "mdi:flash", "input_button.vaatwasser_spoed", "Zo snel mogelijk"),
        ):
            with self.subTest(button=label):
                self.assertEqual(tile["type"], "custom:mushroom-template-card")
                self.assertEqual(tile["primary"], label)
                self.assertEqual(tile["icon"], icon)
                self.assertEqual(tile["entity"], entity)
                self.assertEqual(tile["layout"], "vertical")
                self.assertEqual(tile["card_mod"], style)
                self.assertEqual(tile["tap_action"], {
                    "action": "perform-action", "perform_action": "input_button.press",
                    "target": {"entity_id": entity},
                })
                self.assertEqual(tile["hold_action"], {"action": "none"})
                self.assertEqual(tile["double_tap_action"], {"action": "none"})
                self.assertIn("'Alleen advies' if is_state('input_select.vaatwasser_slim_stand', 'advies')",
                              tile["secondary"])
                self.assertIn(f"else '{description}'", tile["secondary"])

        self.assertEqual(status["type"], "markdown")
        self.assertIn("states('input_text.vaatwasser_slim_status')", status["content"])
        self.assertIn("'' if status in ['unknown', 'unavailable', ''] else status", status["content"])
        for rule in ("background: transparent", "box-shadow: none", "font-size: 11px", "var(--secondary-text-color)"):
            self.assertIn(rule, status["card_mod"]["style"])
        self.assertEqual(
            status["card_mod"]["style"],
            "ha-card { background: transparent; box-shadow: none; padding: 0 4px !important; } "
            "ha-markdown { padding: 2px 8px !important; } "
            "p { margin: 0; font-size: 11px; color: var(--secondary-text-color); }",
        )

    def test_style_falls_back_to_another_tile_in_the_status_grid(self):
        config = dashboard()
        tiles = children(config)[0]["cards"]
        style = tiles[0].pop("card_mod")
        tiles.append({"type": "custom:mushroom-template-card", "card_mod": style})
        grid = children(patch(config))[-1]["card"]["cards"][0]
        self.assertEqual([tile["card_mod"] for tile in grid["cards"]], [style, style])

    def test_idempotent_and_replaces_outdated_controls_in_place(self):
        expected = patch(dashboard())
        self.assertEqual(patch(expected), expected)
        children(expected).append({"type": "markdown", "content": "Einde"})
        outdated = deepcopy(expected)
        children(outdated)[-2]["card"] = {"type": "entity", "entity": "input_button.vaatwasser_slim"}
        self.assertEqual(patch(outdated), expected)
        self.assertNotEqual(outdated, expected)

    def test_refuses_missing_or_ambiguous_targets(self):
        other, kitchen = dashboard()["views"]
        stack = other["cards"][0]
        grid = stack["cards"][0]
        indirect = {"type": stack["type"], "cards": [{"type": "vertical-stack", "cards": [grid]}]}
        for case, config in {
            "missing views": {},
            "missing kitchen": {"views": [other]},
            "duplicate kitchen": {"views": [kitchen, {"path": "keuken"}]},
            "outside cards": {"views": [{"path": "keuken", "badges": [stack]}]},
            "indirect grid": {"views": [{"path": "keuken", "cards": [indirect]}]},
            "duplicate stacks": {"views": [dict(kitchen, cards=kitchen["cards"] + [stack])]},
            "malformed cards": {"views": [{"path": "keuken", "cards": None}]},
        }.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                patch(config)

    def test_helpers_declared_in_package(self):
        text = PACKAGE.read_text(encoding="utf-8")
        controls = json.dumps(children(patch(dashboard()))[-1])
        helpers = set(re.findall(r"input_\w+\.vaatwasser_\w+", controls))
        self.assertEqual(len(helpers), 4)
        for entity in helpers:
            domain, name = entity.split(".")
            self.assertRegex(text, rf"(?m)^{domain}:\n(?: .*\n)*?  {name}:$")
        self.assertIn("sensor.vaatwasser_status", text)


class CommandLine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "in.json"
        self.destination = Path(tmp.name) / "out.json"

    def run_patch(self, data, status):
        self.source.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.source), str(self.destination)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stderr)

    def test_bare_and_websocket_input_produce_bare_config(self):
        for data in (dashboard(), {"type": "result", "success": True, "result": dashboard()}):
            with self.subTest(envelope="result" in data):
                self.run_patch(data, 0)
                self.assertEqual(json.loads(self.destination.read_text(encoding="utf-8")), patch(dashboard()))
                self.destination.unlink()

    def test_mismatch_writes_nothing(self):
        for data in ({"views": []}, {"result": None}, {"views": [{"path": "keuken", "cards": []}]}):
            with self.subTest(data=data):
                self.run_patch(data, 2)
                self.assertFalse(self.destination.exists())
        self.destination.write_bytes(b"keep")
        self.run_patch({}, 2)
        self.assertEqual(self.destination.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
