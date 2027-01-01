#!/usr/bin/env python3
"""Guards hack/ha/team_modules.yaml (tsk-2026-11-22-120). Needs pyyaml and jinja2.
Also runs hack/ha/test_*.py files omitted from the PR workflow.

Run: python3 hack/ha/test_modules.py
The Jinja here is stock Jinja with stubbed HA functions: it checks the logic, not HA itself (that is the twin's job).
"""
import ast
import datetime as dt
import pathlib
import re
import subprocess
import sys
import unittest

import jinja2
import jinja2.sandbox
import yaml

HERE = pathlib.Path(__file__).resolve().parent
TEXT = (HERE / "team_modules.yaml").read_text()
DOC = yaml.safe_load(TEXT)
AUTO = DOC["automation"][0]
ACT = AUTO["actions"]
TPL = DOC["template"][0]
ATTR = TPL["sensor"][0]["attributes"]
LOOP = next(s["repeat"] for s in ACT if "repeat" in s)
GATE = LOOP["sequence"][1]["if"][0]["value_template"]
STEPS = LOOP["sequence"][1]["then"]
SENSOR = "sensor.team_modules"
BACKUP = "sensor.backup_last_successful_automatic_backup"
NOW = 1_800_000_000
OLD = NOW - 3 * 86400
CARD, THEME, INTEG = "update.a_card_update", "update.b_theme_update", "update.a_integration_update"
MODEL = {CARD: "plugin", THEME: "theme", INTEG: "integration"}


def render(src, states, marketplace=(), **ctx):
    env = jinja2.sandbox.ImmutableSandboxedEnvironment()
    get = lambda e: states.get(e, ("unknown", {}))
    env.globals.update(
        state_attr=lambda e, a: get(e)[1].get(a),
        is_state=lambda e, v: get(e)[0] == v,
        states=lambda e: get(e)[0],
        now=lambda: dt.datetime.fromtimestamp(NOW, dt.timezone.utc),
        as_timestamp=lambda v, d=None: dt.datetime.fromisoformat(v).timestamp() if v[:1].isdigit() else d,
        integration_entities=lambda d: list(marketplace) if d == "marketplace" else [],
        device_attr=lambda e, a: MODEL.get(e, "plugin") if a == "model" else None,
    )
    env.tests["match"] = lambda v, p: re.match(p, v) is not None
    env.tests["search"] = lambda v, p: re.search(p, v) is not None
    env.tests["mapping"] = lambda v: isinstance(v, dict)
    out = env.from_string(src).render(**ctx).strip()
    try:
        return ast.literal_eval(out)
    except (ValueError, SyntaxError):
        return out


def iso(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat()


def module(latest="2.0.0", state="on", **over):
    return (state, {"latest_version": latest, "installed_version": "1.0.0", "in_progress": False, **over})


def world(mods=None, since=OLD, last=None, backup=NOW - 600, **over):
    mods = {INTEG: module(), CARD: module(), THEME: module()} if mods is None else mods
    seen = {e: {"versie": s[1]["latest_version"], "sinds": since} for e, s in mods.items()}
    states = {BACKUP: (iso(backup), {}), SENSOR: ("x", {"gezien": seen, "laatste": last or {}}), **mods}
    states.update(over)
    return states, list(mods)


def plan(world_, platform="state", hold=None, first=False):
    """Walk the actions up to the loop; return the ordered targets, or None when a gate stops the run."""
    states, mk = world_
    ctx = {"trigger": {"platform": platform, "from_state": None if first else {}}}
    for step in ACT:
        if "repeat" in step:
            return render(step["repeat"]["for_each"], states, mk, **ctx)
        if step.get("condition") == "template":
            if render(step["value_template"], states, mk, **ctx) not in (True, "True"):
                return None
        elif "variables" in step:
            for key, val in step["variables"].items():
                if key == "houden" and hold is not None:
                    val = hold
                ctx[key] = render(val, states, mk, **ctx) if isinstance(val, str) else val
    raise AssertionError("no loop found")


class Shape(unittest.TestCase):
    def test_trigger_after_backup_only_at_night(self):
        self.assertEqual(AUTO["triggers"], [{"trigger": "state", "entity_id": BACKUP,
                                             "not_from": ["unknown", "unavailable"],
                                             "not_to": ["unknown", "unavailable"]}])
        self.assertNotIn("conditions", AUTO)
        self.assertEqual(AUTO["mode"], "single")
        window = [s for s in ACT if s.get("condition") == "time"]
        self.assertEqual(window, [{"condition": "time", "after": "00:00:00", "before": "06:45:00"}])

    def test_only_marketplace(self):
        self.assertEqual(set(re.findall(r"integration_entities\('([a-z_]+)'\)", TEXT)), {"marketplace"})
        calls = [s["action"] for s in STEPS + ACT if "action" in s]
        self.assertEqual(calls, ["update.install", "homeassistant.restart"])
        install = next(s for s in STEPS if "action" in s)
        self.assertEqual(install["target"], {"entity_id": "{{ repeat.item }}"})
        self.assertNotIn("data", install)
        for bad in ("vastgepind", "firmware", "persistent_notification", "notify."):
            self.assertNotIn(bad, yaml.safe_dump(DOC))

    def test_readback_stops_the_run_and_restart_is_last(self):
        waits = [s for s in STEPS if "wait_template" in s]
        self.assertEqual([w["continue_on_timeout"] for w in waits], [False, False])
        self.assertEqual([s["event_data"]["m"] for s in STEPS if "event" in s],
                         ["{{ dict(m, ok=false) }}", "{{ dict(m, ok=true) }}"])
        self.assertEqual(ACT[-1], {"action": "homeassistant.restart"})

    def test_restart_only_after_an_installed_integration(self):
        gate = ACT[-2]["value_template"]
        for run, mods, want in (("r1", {INTEG: {}}, True), ("r1", {CARD: {}}, False), ("r0", {INTEG: {}}, False)):
            states = {SENSOR: ("x", {"terugrol": {"run": run, "modules": mods}})}
            got = render(gate, states, plan={"integraties": [INTEG]}, run="r1")
            self.assertIn(got, (want, str(want)), (run, mods))


class Loop(unittest.TestCase):
    def test_version_like_2_10_stays_a_string(self):
        states = {CARD: module("2.10", installed_version="2.9")}
        m = render(LOOP["sequence"][0]["variables"]["m"], states, plan={"versies": {CARD: "2.10"}},
                   run="r1", repeat={"item": CARD})
        self.assertEqual((m["versie"], m["vorige"]), ("2.10", "2.9"))
        ev = next(s for s in STEPS if "event" in s)["event_data"]["m"]
        self.assertEqual(render(ev, {}, m=m)["versie"], "2.10")

    def test_newer_version_published_during_the_run_is_skipped(self):
        check = GATE
        for mod, want in ((module("2.0.0"), True), (module("2.0.1"), False), (module("2.0.0", state="off"), False)):
            got = render(check, {CARD: mod}, m={"versie": "2.0.0"}, repeat={"item": CARD})
            self.assertIn(got, (want, str(want)))


class Gates(unittest.TestCase):
    def test_cards_and_themes_before_integrations(self):
        self.assertEqual(plan(world()), [CARD, THEME, INTEG])

    def test_new_module_is_covered_without_a_list(self):
        self.assertEqual(plan(world({"update.brand_new_update": module()})), ["update.brand_new_update"])

    def test_manual_start_stops_at_the_first_gate(self):
        for platform in (None, "event", "time"):
            self.assertIsNone(plan(world(), platform=platform), platform)

    def test_first_publication_of_the_backup_sensor_is_no_backup(self):
        self.assertIsNone(plan(world(), first=True))

    def test_backup_older_than_26_hours(self):
        self.assertIsNone(plan(world(backup=NOW - 93601)))

    def test_too_young_or_newer_than_seen(self):
        self.assertEqual(plan(world(since=NOW - 172799)), [])
        states, mk = world({CARD: module()})
        states[CARD] = module("2.0.1")
        self.assertEqual(plan((states, mk)), [])

    def test_beta_and_prerelease(self):
        for v in ("2.0.0-beta.1", "2.0.0b2", "3.0.0rc1", "v1.2.0a1", "1.0.0-alpha", "2.0.dev3", "1.0.0-pre",
                  "2.0.0-b.1", "2.0.0-a1", "2.0.0-next.1"):
            self.assertEqual(plan(world({CARD: module(v)})), [], v)
        for v in ("v1.2.3", "2026.12.5", "1b2a3f4"):  # the last is a commit id
            self.assertEqual(plan(world({CARD: module(v)})), [CARD], v)

    def test_off_unavailable_busy(self):
        for m in (module(state="off"), module(state="unavailable"), module(in_progress=True)):
            self.assertEqual(plan(world({CARD: m})), [])

    def test_hold_list(self):
        self.assertEqual(plan(world(), hold={INTEG: "reason"}), [CARD, THEME])

    def test_no_memory(self):
        self.assertIsNone(plan(world(**{SENSOR: ("unknown", {})})))

    def test_failure_blocks_until_fixed_held_or_newer(self):
        last = {"entity": CARD, "versie": "2.0.0", "ok": False, "sinds": OLD}
        for state in ("on", "unavailable"):
            self.assertIsNone(plan(world(last=last, **{CARD: module(state=state)})))
        self.assertIsNotNone(plan(world(last=last, **{CARD: module(state="off")})))
        self.assertIsNotNone(plan(world(last=last, **{CARD: module("2.0.1")})))
        self.assertIsNotNone(plan(world(last=last), hold={CARD: "reason"}))
        self.assertIsNotNone(plan(world(last={**last, "ok": True})))


class Memory(unittest.TestCase):
    def attr(self, name, old, states=None, marketplace=(), user=None, kind="record", **data):
        this = type("This", (), {"attributes": {name: old, "laatste": old}})()
        return render(ATTR[name], states or {}, marketplace, this=this, houden={},
                      trigger={"id": kind, "event": {"data": {"m": data}, "context": {"user_id": user}}})

    def test_age_is_kept_and_reset(self):
        old = {CARD: {"versie": "2.0.0", "sinds": OLD}}
        self.assertEqual(self.attr("gezien", old, {CARD: module()}, [CARD], kind="tick"), old)
        self.assertEqual(self.attr("gezien", old, {}, [], kind="start"), old)  # marketplace not loaded yet
        self.assertEqual(self.attr("gezien", old, {CARD: ("unavailable", {})}, [CARD]), old)
        self.assertEqual(self.attr("gezien", old, {CARD: module("2.1.0"), THEME: module()}, [CARD, THEME]),
                         {CARD: {"versie": "2.1.0", "sinds": NOW}, THEME: {"versie": "2.0.0", "sinds": NOW}})

    def test_record_only_without_a_user(self):
        old = {"entity": CARD, "versie": "1", "ok": False, "sinds": OLD}
        new = {"entity": CARD, "versie": "2", "ok": True}
        self.assertEqual(self.attr("laatste", old, **new), {**new, "sinds": NOW})
        self.assertEqual(self.attr("laatste", old, user="abc", **new), old)
        self.assertEqual(self.attr("laatste", old, kind="tick"), old)

    def test_way_back(self):
        rec = dict(entity=CARD, vorige="1.0.0", versie="2.0.0", run="r1")
        first = self.attr("terugrol", {}, **rec)
        self.assertEqual(first, {"run": "r1", "modules": {CARD: {"van": "1.0.0", "naar": "2.0.0"}}})
        both = self.attr("terugrol", first, **{**rec, "entity": THEME})
        self.assertEqual(set(both["modules"]), {CARD, THEME})
        self.assertEqual(set(self.attr("terugrol", both, **{**rec, "run": "r2"})["modules"]), {CARD})
        self.assertEqual(self.attr("terugrol", both, user="abc", **rec), both)

    def test_stop_is_visible(self):
        bad = {"entity": CARD, "versie": "2.0.0", "ok": False, "sinds": OLD}
        self.assertIn(self.attr("gestopt", bad, {CARD: module()}), (True, "True"))
        for states in ({CARD: module(state="off")}, {CARD: module("2.0.1")}):
            self.assertIn(self.attr("gestopt", bad, states), (False, "False"))
        for fine in ({}, {**bad, "ok": True}):
            self.assertIn(self.attr("gestopt", fine, {CARD: module()}), (False, "False"))


class OtherHATests(unittest.TestCase):
    def test_files_missing_from_workflow(self):
        root = HERE.parents[1]
        workflow = (root / ".github/workflows/pr-checks.yaml").read_text()
        for path in sorted(HERE.glob("test_*.py")):
            relative = path.relative_to(root).as_posix()
            if path.name == "test_modules.py" or relative in workflow:
                continue
            with self.subTest(file=relative):
                result = subprocess.run(
                    [sys.executable, "-B", relative], cwd=root, timeout=120,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stdout[-2000:])


if __name__ == "__main__":
    unittest.main()
