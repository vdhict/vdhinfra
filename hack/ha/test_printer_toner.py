#!/usr/bin/env python3
"""Offline automation tests. Run python3 hack/ha/test_printer_toner.py with PyYAML and Jinja2."""
import ast
import pathlib
import unittest

import jinja2.sandbox
import yaml

MAIN = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main"
SOURCE = (MAIN / "components/ha-printer/printer_toner.pakket").read_text()
DOC = yaml.safe_load(SOURCE)
AUTOMATION, = DOC["automation"]
SENSOR = "sensor.mfc_l8390cdw_resterende_zwarte_toner"
RESERVE = "input_number.printer_zwarte_toner_reserve"
REGEL = "input_text.printer_zwarte_toner_regel"
ENV = jinja2.sandbox.ImmutableSandboxedEnvironment(undefined=jinja2.StrictUndefined)


def fire(black, reserve, trigger_id="sensor", previous=None):
    states = {SENSOR: str(black), RESERVE: str(float(reserve))}
    trigger = {"id": trigger_id}
    if trigger_id != "start":
        trigger["from_state"] = None if previous is None else {"state": str(previous)}
        trigger["to_state"] = {"state": states[SENSOR if trigger_id == "sensor" else RESERVE]}
    ctx = {"states": states.__getitem__, "trigger": trigger}

    def render(template):
        return ENV.from_string(template).render(**ctx).strip()

    def passes(step):
        condition, = step["if"]
        assert condition["condition"] == "template"
        return ast.literal_eval(render(condition["value_template"])) is True

    swap, variables, write, order = AUTOMATION["actions"]
    if passes(swap):
        decrement, delay = swap["then"]
        assert decrement["action"] == "input_number.decrement"
        assert decrement["target"]["entity_id"] == RESERVE
        assert delay == {"delay": "00:00:02"}
        states[RESERVE] = str(reserve - 1)

    for key, template in variables["variables"].items():
        ctx[key] = ast.literal_eval(render(template))
    assert write["action"] == "input_text.set_value"
    assert write["target"]["entity_id"] == REGEL
    line = render(write["data"]["value"])
    notification = None
    if passes(order):
        create, = order["then"]
        assert create["action"] == "persistent_notification.create"
        notification = {key: render(value) for key, value in create["data"].items()}
    return line, notification


class PrinterToner(unittest.TestCase):
    def test_package_scope(self):
        self.assertEqual(list(DOC), ["automation"])
        self.assertNotIn("notify.", SOURCE.lower())
        self.assertNotIn("binary_sensor.kantoor_mfc_l8390cdw_low_toner", SOURCE)
        self.assertEqual(AUTOMATION["id"], "printer_toner_voorraad_pakket")
        self.assertEqual((AUTOMATION["mode"], AUTOMATION["max"]), ("queued", 10))
        self.assertCountEqual(AUTOMATION["triggers"], [
            {"trigger": "state", "entity_id": SENSOR, "id": "sensor"},
            {"trigger": "state", "entity_id": RESERVE, "id": "reserve"},
            {"trigger": "homeassistant", "event": "start", "id": "start"},
        ])

    def test_colour_only_low(self):
        self.assertEqual(fire(30, 0), (
            "Printer: zwarte toner 30%, 0 reserve op de plank, niets nodig.", None))

    def test_order_except_on_start(self):
        line = "Printer: zwarte toner laag (10%) en geen reserve, bestellen nodig."
        notification = {
            "notification_id": "printer_zwart_bestellen",
            "title": "Printer: zwarte toner bestellen",
            "message": "Zwart 10% en geen reserve. Voorbereide bestelling: huismerk TN-249BK.",
        }
        for trigger in ("sensor", "reserve", "start"):
            with self.subTest(trigger=trigger):
                self.assertEqual(fire(10, 0, trigger), (line, None if trigger == "start" else notification))
        self.assertIsNotNone(fire(0, 0)[1])
        self.assertIsNone(fire(11, 0)[1])

    def test_spare_available(self):
        self.assertEqual(fire(10, 1), (
            "Printer: zwarte toner laag (10%), wisselen kan, 1 reserve op de plank.", None))

    def test_unavailable(self):
        self.assertEqual(fire("unavailable", 0), (
            "Printer: zwarte toner niet te lezen, 0 reserve op de plank.", None))

    def test_swap_before_writing_line(self):
        for previous, black, reserve, remaining in [
            (30, 100, 1, 0), (30, 90, 2, 1), (31, 100, 1, 1), (30, 89, 1, 1),
            ("unavailable", 100, 1, 1), (None, 100, 1, 1), (30, 100, 0, 0),
        ]:
            with self.subTest(previous=previous, black=black, reserve=reserve):
                self.assertEqual(fire(black, reserve, previous=previous), (
                    f"Printer: zwarte toner {black}%, {remaining} reserve op de plank, niets nodig.", None))

    def test_component_in_both_apps(self):
        for app in ("ha-twin/ha-twin", "home-automation/home-assistant"):
            with self.subTest(app=app):
                config = yaml.safe_load((MAIN / "apps" / app / "app/kustomization.yaml").read_text())
                self.assertIn("../../../../components/ha-printer", config["components"])


if __name__ == "__main__":
    unittest.main()
