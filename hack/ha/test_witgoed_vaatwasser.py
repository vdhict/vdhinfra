#!/usr/bin/env python3
"""Offline planner and action tests. Run python3 hack/ha/test_witgoed_vaatwasser.py
with PyYAML and Jinja2 installed.
"""
import ast
import datetime as dt
import functools
import pathlib
import re
import unittest
from zoneinfo import ZoneInfo

import jinja2.sandbox
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "kubernetes/main/components/ha-witgoed/witgoed_vaatwasser.pakket").read_text()
DOC = yaml.safe_load(SOURCE)
ARM, FOLLOW = DOC["automation"]
SCRIPT = DOC["script"]["vaatwasser_slim_plan"]["sequence"]
TZ = ZoneInfo("Europe/Amsterdam")
UTC = dt.timezone.utc
STAND = "input_select.vaatwasser_slim_stand"
TRACK = "input_text.vaatwasser_slim_plan"
STATUS = "input_text.vaatwasser_slim_status"
START = "input_datetime.vaatwasser_slim_start"
DIRECT = "input_boolean.witgoed_direct"
MACHINE = "sensor.vaatwasser_status"
REMOTE = "binary_sensor.vaatwasser_start_op_afstand"
DOOR = "sensor.vaatwasser_deur"
DELAY = "number.vaatwasser_begin_relatief"
PROGRAM = "select.vaatwasser_geselecteerd_programma"
VARIO = "switch.vaatwasser_vario_speed"
OPTIES_UIT = {VARIO: "off", "switch.vaatwasser_halve_lading": "off", "switch.vaatwasser_intensieve_zone": "off",
              "switch.vaatwasser_extra_stille_modus": "unavailable"}
ECO = "dishcare_dishwasher_program_eco_50"
COMMAND = "home_connect.start_selected_program"
OPTION = "b_s_h_common_option_start_in_relative"
CALL = "script.witgoed_omroep"
WRITE = "input_text.set_value"


def local(hour, minute=0, day=7):
    return dt.datetime(2026, 10, day, hour, minute, tzinfo=TZ)


def as_timestamp(value, default=None):
    if isinstance(value, str):
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return default
    return value.timestamp() if isinstance(value, dt.datetime) else default


def prices(clock, rate):
    """UTC quarter starts, alternating native datetimes and ISO strings."""
    result = []
    first = int(clock.timestamp()) // 900 * 900
    for i in range(36 * 4):
        t = dt.datetime.fromtimestamp(first + 900 * i, UTC)
        result.append({"start_date": t if i % 2 else t.isoformat(),
                       "price_tax_included": {"amount": round(rate(t.astimezone(TZ)) * 1e7)}})
    return result


ENV = jinja2.sandbox.ImmutableSandboxedEnvironment(undefined=jinja2.StrictUndefined)
ENV.globals.update(as_datetime=lambda t: dt.datetime.fromtimestamp(t, UTC),
                   as_local=lambda t: t.astimezone(TZ), as_timestamp=as_timestamp,
                   timedelta=dt.timedelta)
compile_template = functools.lru_cache(None)(ENV.from_string)


def walk(steps, states, clock, forecast=None, solar=None, reply="delayedstart", delta=0, **ctx):
    calls = []

    def state_attr(entity, attr):
        assert (entity, attr) == ("sensor.zonneplan_current_quarter_hourly_electricity_tariff", "forecast")
        return forecast

    def render(value):
        if not isinstance(value, str) or "{" not in value:
            return value
        out = compile_template(value).render(
            now=lambda: clock, states=lambda e: states.get(e, "unknown"),
            is_state=lambda e, v: states.get(e) == v, state_attr=state_attr,
            device_id=lambda e: "device:" + e, **ctx).strip()
        try:
            return ast.literal_eval(out)
        except (ValueError, SyntaxError):
            return out

    def passes(step):
        assert step["condition"] == "template"
        return render(step["value_template"]) is True

    class Stop(Exception):
        pass

    def run(sequence):
        for step in sequence:
            if "stop" in step:
                raise Stop(ctx.get(step.get("response_variable")))
            if "condition" in step:
                if not passes(step):
                    return
            elif "variables" in step:
                for key, value in step["variables"].items():
                    ctx[key] = render(value)
            elif "if" in step:
                branch = "then" if all(map(passes, step["if"])) else "else"
                run(step.get(branch, []))
            elif "delay" in step:
                pass
            elif "wait_template" in step:
                assert step["timeout"] == "00:02:00" and step["continue_on_timeout"]
                ctx["wait"] = {"completed": render(step["wait_template"]) is True}
            else:
                action = step["action"]
                target = step.get("target", {}).get("entity_id")
                data = {k: render(v) for k, v in step["data"].items()}
                calls.append((action, target, data))
                if action == WRITE:
                    states[target] = data["value"]
                elif action == "input_datetime.set_datetime":
                    states[target] = data["timestamp"]
                elif action == "forecast_solar.get_forecast":
                    assert step["continue_on_error"]
                    assert data == {"resolution": "hourly", "config_entry": "01JD89X0ZVS09KJ8SSS811CVAW"}
                    if solar is not None:
                        ctx[step["response_variable"]] = {"watts": solar}
                elif action == "script.vaatwasser_slim_plan":
                    _, ctx[step["response_variable"]] = walk(SCRIPT, states, clock, forecast, solar, **data)
                elif action == COMMAND:
                    assert step["continue_on_error"]
                    states[MACHINE] = reply
                    states[DELAY] = str(data[OPTION] + delta)
                else:
                    assert action == CALL and step["continue_on_error"]

    try:
        run(steps)
    except Stop as stop:
        return calls, stop.args[0]
    return calls, None


def plan(clock, mode, program=ECO, forecast=None, solar=None):
    return walk(SCRIPT, {PROGRAM: program, **OPTIES_UIT}, clock, forecast, solar, modus=mode)[1]


class Planner(unittest.TestCase):
    def test_fixtures(self):
        def flat(t):
            return 0.30

        def cheap(a, b):
            return lambda t: 0.10 if a <= t.hour < b else 0.30

        sun = {local(h).isoformat(): 3000 if 12 <= h < 15 else 200 for h in range(24)}
        cases = [
            # Mode, arm time, programme, rate, solar, expected start and reason.
            ("slim", local(9), ECO, cheap(11, 16), None, local(10, 45), "slim"),
            ("slim", local(14), ECO, flat, None, local(14), "zacht_onhaalbaar"),
            ("slim", local(19), ECO, flat, None, local(2, 45, 8), "slim"),
            ("slim", local(19), ECO, cheap(3, 8), None, local(3, day=8), "slim"),
            ("slim", local(18, 30), "auto", flat, None, local(7, day=8), "slim"),
            ("direct", local(21), ECO, flat, None, local(2, 45, 8), "direct"),
            ("direct", local(10), ECO, cheap(11, 16), None, local(10), "direct"),
            ("spoed", local(10), ECO, lambda t: .40 if t.hour == 10 else .30, None, local(10), "spoed_nu"),
            ("spoed", local(10), ECO, lambda t: .80 if t.hour == 10 else .30, None, local(11), "spoed_uur"),
            ("spoed", local(21), ECO, flat, None, local(2, 45, 8), "spoed_terugval"),
            ("slim", local(9), ECO, None, None, local(9), "slim"),
            ("slim", local(9), ECO, flat, sun, local(10, 30), "slim"),
            ("slim", local(21, day=24), ECO, flat, None, local(2, 45, 25).replace(fold=1), "slim"),
            ("slim", local(23, 30, 24), "auto", flat, None, local(7, day=25), "slim"),
            ("slim", local(6, 50), "auto", flat, None, local(7), "slim"),
            ("slim", local(7), "auto", cheap(11, 15), None, local(10), "slim"),
        ]
        for mode, clock, prog, rate, solar, expected, reason in cases:
            with self.subTest(mode=mode, clock=clock, expected=expected):
                result = plan(clock, mode, prog, prices(clock, rate) if rate else None, solar)
                self.assertEqual((result["ok"], result["start"], result["reden"]),
                                 (True, expected.timestamp(), reason))

    def test_synthetic_durations(self):
        # C5 and C19 exercise the original evening rule and a wider margin.
        # Inject them into the template only. The HA script has fixed bounds.
        template = SCRIPT[1]["variables"]["plan"]
        steps = [{"variables": {"plan": template}}, SCRIPT[-1]]
        for clock, durations, expected in [(local(18), (150, 130, 170), local(19)),
                                           (local(19), (281, 249, 311), local(3, day=8))]:
            data = prices(clock, lambda t: .10 if 19 <= t.hour < 22 else .30)
            duration, short, long = durations
            _, result = walk(steps, {}, clock, data, modus="slim", prog="test",
                             duur=duration, kort=short, lang=long)
            self.assertEqual((result["start"], result["reden"]), (expected.timestamp(), "slim"))

    def test_spoed_threshold(self):
        clock = local(10)
        # A 15 ct difference for one hour saves exactly 5 ct/kWh over three hours.
        for rate, expected in [(.45, clock), (.4501, local(11))]:
            data = prices(clock, lambda t: rate if t.hour == 10 else .30)
            result = plan(clock, "spoed", "auto", data)
            self.assertEqual(result["start"], expected.timestamp())

    def test_quarter_prices(self):
        clock = local(9)
        data = prices(clock, lambda t: 0.90 if t == clock else 0.30)
        self.assertEqual(plan(clock, "slim", "auto", data)["start"], local(9, 15).timestamp())
        # 3 hours at 480 W, including 5 minutes at the higher rate.
        self.assertEqual(plan(local(9, 10), "direct", "auto", data)["kosten"], 0.456)
        for invalid in [None, [], "bad", {}, [None, {}, {"price_tax_included": None}],
                        data[:5] + data[6:], [dict(data[0], start_date="bad")] + data[1:],
                        [dict(data[0], price_tax_included={"amount": "bad"})] + data[1:]]:
            self.assertEqual(plan(clock, "slim", "auto", invalid)["start"], clock.timestamp())

    def test_envelope(self):
        for day in (7, 25):
            midnight = int(local(0, day=day).timestamp())
            tomorrow = int(local(0, day=day + 1).timestamp())
            for n in range(midnight, tomorrow, 1800):
                clock = dt.datetime.fromtimestamp(n, TZ)
                data = prices(clock, lambda t: .01 if t.hour < 6 else .40)
                for prog, short, long in [(ECO, 259, 301), ("unknown", 0, 330)]:
                    for mode in ("slim", "direct", "spoed"):
                        with self.subTest(clock=clock, prog=prog, mode=mode):
                            result = plan(clock, mode, prog, data)
                            self.assertTrue(result["ok"])
                            start = result["start"]
                            self.assertTrue(n <= start <= n + 30 * 3600)
                            self.assertTrue(start == n or start % 900 == 0)
                            ends = [dt.datetime.fromtimestamp(start + m * 60, TZ)
                                    for m in range(short, long + 1)]
                            self.assertTrue(all(7 <= t.hour < 23 and t.date() == ends[0].date() for t in ends))


def fire(automation, states, clock, trigger, **kwargs):
    steps = automation["conditions"] + automation["actions"]
    return walk(steps, states, clock, trigger=trigger, **kwargs)[0]


class Automation(unittest.TestCase):
    def setUp(self):
        self.clock = local(9)
        self.states = {STAND: "live", MACHINE: "ready", REMOTE: "on", DOOR: "closed",
                       PROGRAM: ECO, DIRECT: "off", TRACK: "", **OPTIES_UIT}

    def press(self, button="slim", previous=local(8).isoformat(), age=2, **kwargs):
        trigger = {"id": button, "from_state": None if previous is None else {"state": previous},
                   "to_state": {"state": (self.clock - dt.timedelta(seconds=age)).isoformat()}}
        return fire(ARM, self.states, self.clock, trigger, **kwargs)

    def test_real_press(self):
        for stand in ("uit", "unknown", "unavailable"):
            self.states[STAND] = stand
            self.assertEqual(self.press(), [])
        self.states[STAND] = "live"
        for previous in (None, "unavailable", "", "invalid", local(9).isoformat()):
            self.assertEqual(self.press(previous=previous, age=0), [])
        for age in (-1, 30, 60):
            self.assertEqual(self.press("spoed", age=age), [])

    def test_first_press_of_new_button(self):
        self.assertIn(COMMAND, [action for action, _, _ in self.press(previous="unknown")])

    def test_options_widen_the_window(self):
        # Met VarioSpeed (of een onbekende stand) kan Eco kort zijn: nooit een eind voor 07:00.
        for state in ("on", "unavailable"):
            self.clock = local(19)
            self.states.update({VARIO: state, MACHINE: "ready", TRACK: ""})
            self.press()
            self.assertEqual(self.states[START], local(7, day=8).timestamp())

    def test_preconditions(self):
        for entity, state, reason in [(MACHINE, "run", "niet gereed"), (DOOR, "open", "deur"),
                                      (REMOTE, "off", "afstand"), (DOOR, "unknown", "deur")]:
            with self.subTest(entity=entity, state=state):
                old = self.states[entity]
                self.states[entity] = state
                (action, target, data), = self.press()
                self.assertEqual((action, target), (WRITE, STATUS))
                self.assertIn(reason, data["value"])
                self.states[entity] = old

    def test_no_replanning(self):
        self.states.update({MACHINE: "delayedstart", DIRECT: "on"})
        for source in ("ha", "advies", ""):
            tracker = f"{source}|{int(local(11).timestamp())}|slim|100" if source else ""
            self.states[TRACK] = tracker
            for button in ("slim", "spoed"):
                value = "Al gepland om 11:00" if source == "ha" else "Al gepland"
                self.assertEqual(self.press(button), [(WRITE, STATUS, {"value": value})])
                self.assertEqual(self.states[TRACK], tracker)

    def test_advice_and_mode(self):
        self.states[STAND] = "advies"
        n = int(self.clock.timestamp())
        for direct, button, mode in [("off", "slim", "slim"), ("on", "slim", "direct"),
                                     ("on", "spoed", "spoed")]:
            self.states[DIRECT] = direct
            calls = self.press(button)
            self.assertEqual([target for _, target, _ in calls], [None, TRACK, START, STATUS])
            self.assertFalse(any(action in (COMMAND, CALL) for action, _, _ in calls))
            self.assertEqual(self.states[TRACK], f"advies|{n+60}|{mode}|{n-2}")
            self.assertEqual(self.states[START], n + 60)
            self.assertIn("Advies", self.states[STATUS])

    def test_live_once(self):
        for hour, delay in [(9, 60), (21, 5 * 3600 + 45 * 60)]:
            self.clock = local(hour)
            self.states[MACHINE] = "ready"
            calls = self.press(delta=179)
            n = int(self.clock.timestamp())
            self.assertEqual(self.states[TRACK], f"ha|{n+delay}|slim|{n-2}")
            self.assertEqual(self.states[START], n + delay)
            self.assertEqual([action for action, _, _ in calls],
                             ["script.vaatwasser_slim_plan", WRITE, "input_datetime.set_datetime", COMMAND, WRITE])
            self.assertEqual(calls[1][1], TRACK)
            self.assertEqual(calls[3][2], {"device_id": "device:" + MACHINE, OPTION: delay})
            self.assertIn("Start", self.states[STATUS])

    def test_minimum_delay_cannot_push_end_to_2300(self):
        for minute, program in [(58, ECO), (29, "auto")]:
            self.clock = local(17, minute)
            self.states[PROGRAM] = program
            self.assertEqual([target for _, target, _ in self.press()], [None, STATUS])
            self.assertIn("veilige", self.states[STATUS])
            self.assertEqual(self.states[TRACK], "")

    def test_failure_once(self):
        for reply, delta in [("ready", 0), ("unavailable", 0), ("delayedstart", 181),
                             ("delayedstart", -181), ("run", 0)]:
            with self.subTest(reply=reply, delta=delta):
                self.states[MACHINE] = "ready"
                calls = self.press(reply=reply, delta=delta)
                message = {"run": "De vaatwasser negeerde het uitstel en is nu al gestart.",
                           "delayedstart": "De vaatwasser staat uitgesteld, maar de starttijd klopt niet. Kijk even op de machine."
                           }.get(reply, "De vaatwasser kon niet starten.")
                self.assertEqual(sum(a == COMMAND for a, _, _ in calls), 1)
                self.assertEqual([d for a, _, d in calls if a == CALL], [{"tekst": message}])
                self.assertEqual(self.states[TRACK], "")
                self.assertEqual(self.states[STATUS], message)

    def test_follow(self):
        self.assertNotIn("home_connect", str(FOLLOW))
        n = int(self.clock.timestamp())
        for source, state, delay, text in [
            ("ha", "ready", 3600, "geannuleerd"), ("ha", "run", 601, "eerder"),
            ("ha", "run", 600, None), ("ha", "delayedstart", 3600, None),
            ("advies", "run", 3600, "advies"), ("", "run", 0, "gestart"),
            ("", "delayedstart", 0, "uitgesteld"), ("", "ready", 0, None),
        ]:
            with self.subTest(source=source, state=state, delay=delay):
                self.states[TRACK] = f"{source}|{n+delay}|slim|{n}" if source else ""
                trigger = {"id": "geannuleerd" if state == "ready" else "actief", "to_state": {"state": state}}
                calls = fire(FOLLOW, self.states, self.clock, trigger)
                if text is None:
                    self.assertEqual(calls, [])
                else:
                    self.assertTrue(all(a == WRITE and e in (STATUS, TRACK) for a, e, _ in calls))
                    self.assertIn(text, self.states[STATUS])
                    self.assertEqual(self.states[TRACK], "")

    def test_silent_cleanup(self):
        trigger = {"id": "afgelopen", "to_state": {"state": "finished"}}
        for source in ("ha", "advies", ""):
            self.states[TRACK] = f"{source}|100|slim|40" if source else ""
            calls = fire(FOLLOW, self.states, self.clock, trigger)
            self.assertEqual(calls, [(WRITE, TRACK, {"value": ""})] if source == "ha" else [])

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

    def test_package_scope(self):
        expected = {
            "input_button": ["vaatwasser_slim", "vaatwasser_spoed"],
            "input_select": ["vaatwasser_slim_stand"],
            "input_datetime": ["vaatwasser_slim_start"],
            "input_text": ["vaatwasser_slim_plan", "vaatwasser_slim_status"],
            "script": ["vaatwasser_slim_plan"],
            "automation": ["vaatwasser_slim_plannen", "vaatwasser_slim_volgen"],
        }
        self.assertCountEqual(DOC, expected)
        for domain, names in expected.items():
            items = DOC[domain]
            self.assertCountEqual([a["id"] for a in items] if domain == "automation" else items.keys(), names)
        self.assertEqual(DOC["input_select"]["vaatwasser_slim_stand"]["options"], ["uit", "advies", "live"])
        self.assertNotIn("initial:", SOURCE)
        self.assertEqual(ARM["mode"], "single")
        self.assertCountEqual([(t["trigger"], t["entity_id"], t["id"]) for t in ARM["triggers"]],
                              [("state", "input_button.vaatwasser_" + b, b) for b in ("slim", "spoed")])
        self.assertNotRegex(SOURCE.lower(), r"button\.press|\.(?:stop|pause)|child[ _-]?lock|notify\.|"
                                             r"person\.|wasmachine|droger|input_number\.|script\.witgoed_(?!omroep)")
        # Schakelaars worden alleen gelezen (is_state): de duur hangt ervan af.
        reads = re.findall(r"is_state\('switch\.vaatwasser_[a-z_]+', '(?:on|off)'\)", SOURCE)
        self.assertEqual(len(reads), SOURCE.count("switch."))
        self.assertEqual(SOURCE.count(DIRECT), 1)
        self.assertIn("is_state('" + DIRECT + "', 'on')", SOURCE)
        self.assertEqual(re.findall(r"home_connect\.\w+", SOURCE), [COMMAND])
        self.assertEqual(set(re.findall(r"action: (\S+)", SOURCE)),
                         {WRITE, "input_datetime.set_datetime", "forecast_solar.get_forecast",
                          "script.vaatwasser_slim_plan", COMMAND, CALL})


if __name__ == "__main__":
    unittest.main()
