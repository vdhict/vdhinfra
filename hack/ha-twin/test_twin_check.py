"""Unit tests for the pure parts of twin-check.py (T4 sweeps, T6 expectation check) and for twin-eval.py.
No Home Assistant, no cluster, no PyYAML needed: automations are given as the dicts YAML would parse to.
Run: python3 hack/ha-twin/test_twin_check.py"""
import importlib.util, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("twin_check", os.path.join(HERE, "twin-check.py"))
tc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tc)

LAMP = {"condition": "state", "entity_id": "sensor.v7_lamp", "state": "on"}
EVT = {"event": "v7_restore_marker"}
# chg-2026-09-05-001 as first built: a bare condition inside if/then
BUGGY = {"id": "v7", "actions": [{"if": [{"condition": "state", "entity_id": "sensor.v7_return", "state": "on"}],
                                  "then": [LAMP, EVT]}, {"event": "turnoff"}]}
# its fix: if -> stop
FIXED = {"id": "v7", "actions": [{"if": [{"condition": "state", "entity_id": "sensor.v7_return", "state": "on"}],
                                  "then": [{"if": [{"condition": "not", "conditions": [LAMP]}], "then": [{"stop": "x"}]}, EVT]},
                                 {"event": "turnoff"}]}


class Sweep(unittest.TestCase):
    def test_v7_buggy_is_flagged_with_its_path(self):
        n, _ = tc.sweep_automations([BUGGY], "automations.yaml")
        self.assertEqual(n, ["automations.yaml:v7:action/0/then/0"])

    def test_v7_fixed_is_clean(self):
        self.assertEqual(tc.sweep_automations([FIXED], "a.yaml")[0], [])

    def test_top_level_bare_conditions_are_fine(self):
        a = {"id": "t", "action": [LAMP, EVT, LAMP]}
        self.assertEqual(tc.sweep_automations([a], "a.yaml")[0], [])

    def test_legacy_action_key_and_single_dict(self):
        a = {"id": "t", "action": {"if": [], "then": [LAMP]}}
        self.assertEqual(len(tc.sweep_automations([a], "a.yaml")[0]), 1)

    def test_every_nested_container_is_walked(self):
        a = {"id": "t", "actions": [
            {"if": [], "then": [EVT], "else": [LAMP]},
            {"choose": [{"conditions": [], "sequence": [LAMP]}], "default": [LAMP]},
            {"repeat": {"count": 2, "sequence": [LAMP]}},
            {"parallel": [LAMP, {"sequence": [LAMP]}]},
            {"sequence": [LAMP]}]}
        paths = tc.sweep_automations([a], "a.yaml")[0]
        self.assertEqual(len(paths), 7, paths)

    def test_conditions_in_if_and_choose_conditions_are_not_actions(self):
        a = {"id": "t", "actions": [{"if": [LAMP], "then": [EVT]}, {"choose": [{"conditions": [LAMP], "sequence": [EVT]}]}]}
        self.assertEqual(tc.sweep_automations([a], "a.yaml")[0], [])

    def test_garbage_does_not_crash(self):
        for bad in (None, "x", 3, [None, "x", {"actions": "y"}], [{"actions": [None, 3, {"then": "z"}]}]):
            tc.sweep_automations(bad, "a.yaml")

    def test_entity_refs_literals_only(self):
        a = {"actions": [{"target": {"entity_id": ["light.a", "{{ x }}"]}}, {"entity_id": "switch.b"}, {"entity_id": 5}]}
        self.assertEqual(sorted(tc.entity_refs(a)), ["light.a", "switch.b"])


class MissingRefs(unittest.TestCase):
    def test_missing_registry_state_and_scenario_mocks(self):
        refs = [("a", "light.in_registry"), ("a", "light.in_states"), ("a", "sensor.mock"), ("a", "light.gone")]
        sc = [{"given": {"sensor.mock": "on"}}]
        self.assertEqual(tc.missing_refs(refs, {"light.in_registry"}, {"light.in_states"}, sc), ["a>light.gone"])
        self.assertEqual(tc.missing_refs(refs, {"light.in_registry"}, {"light.in_states"}, []),
                         ["a>light.gone", "a>sensor.mock"])


class Expect(unittest.TestCase):
    def test_reaches_and_not_reaches(self):
        t = {"action/0", "action/0/then/0", "action/1"}
        self.assertEqual(tc.check_expect(t, {"reaches": ["action/0"], "not_reaches": ["action/1"]}), ["reached action/1"])
        self.assertEqual(tc.check_expect(t, {"reaches": ["action/2"]}), ["missing action/2"])
        self.assertEqual(tc.check_expect(t, {"reaches": ["action/0"], "not_reaches": ["action/2"]}), [])
        self.assertEqual(tc.check_expect(t, {}), [])


def good():
    return {"state": "RUNNING", "location_name": "TWIN", "version": "x", "entities": 10, "unavailable_or_unknown": 1,
            "t4_automations_unavailable": [], "t4_nested_bare_condition": [], "t4_missing_refs": [],
            "t5_template_unavailable": [], "t5_template_errors": 0, "t6": []}


def evaluate(res, base):
    with tempfile.TemporaryDirectory() as d:
        r, b = os.path.join(d, "r.json"), os.path.join(d, "b.json")
        json.dump(res, open(r, "w")); open(r).close()
        if base is not None:
            json.dump(base, open(b, "w"))
        p = subprocess.run([sys.executable, os.path.join(HERE, "twin-eval.py"), r, b], capture_output=True, text=True)
        return p.returncode, p.stdout, (json.load(open(b)) if os.path.exists(b) else None)


class Eval(unittest.TestCase):
    def base(self):
        b = good(); del b["t6"]; return b

    def test_all_good_passes(self):
        rc, out, _ = evaluate(good(), self.base())
        self.assertEqual(rc, 0, out)
        self.assertIn("SKIP T7", out)

    def test_new_nested_condition_fails_t4b(self):
        r = good(); r["t4_nested_bare_condition"] = ["automations.yaml:v7:action/0/then/0"]
        rc, out, _ = evaluate(r, self.base())
        self.assertEqual(rc, 1); self.assertIn("FAIL T4b", out)

    def test_preexisting_nested_condition_is_baseline_not_failure(self):
        r = good(); r["t4_nested_bare_condition"] = ["a:b:action/0/then/0"]
        b = self.base(); b["t4_nested_bare_condition"] = ["a:b:action/0/then/0"]
        self.assertEqual(evaluate(r, b)[0], 0)

    def test_failed_scenario_fails_t6(self):
        r = good(); r["t6"] = [{"id": "s", "ok": False, "why": "reached action/1"}]
        rc, out, _ = evaluate(r, self.base())
        self.assertEqual(rc, 1); self.assertIn("FAIL T6", out)

    def test_skipped_scenario_is_not_a_failure(self):
        r = good(); r["t6"] = [{"id": "s", "ok": True, "skipped": True}]
        self.assertEqual(evaluate(r, self.base())[0], 0)

    def test_new_unavailable_automation_fails_t4a(self):
        r = good(); r["t4_automations_unavailable"] = ["automation.x"]
        self.assertEqual(evaluate(r, self.base())[0], 1)

    def test_new_missing_reference_fails_t4c(self):
        r = good(); r["t4_missing_refs"] = ["a>light.gone"]
        self.assertEqual(evaluate(r, self.base())[0], 1)

    def test_template_unavailable_and_errors_fail_t5(self):
        r = good(); r["t5_template_unavailable"] = ["sensor.t"]
        self.assertEqual(evaluate(r, self.base())[0], 1)
        r = good(); r["t5_template_errors"] = 3
        b = self.base(); b["t5_template_errors"] = 2
        self.assertEqual(evaluate(r, b)[0], 1)

    def test_not_running_or_not_twin_fails_t2(self):
        for k, v in (("state", "NOT_RUNNING"), ("location_name", "Thuis")):
            r = good(); r[k] = v
            self.assertEqual(evaluate(r, self.base())[0], 1)

    def test_result_without_t4_to_t6_fields_fails(self):
        r = {"state": "RUNNING", "location_name": "TWIN", "version": "x", "entities": 1, "unavailable_or_unknown": 0}
        self.assertEqual(evaluate(r, None)[0], 1)

    def test_old_baseline_is_extended_not_judged(self):
        old = {"state": "RUNNING", "entities": 10, "unavailable_or_unknown": 1}
        r = good(); r["t5_template_unavailable"] = ["sensor.t"]; r["t4_automations_unavailable"] = ["automation.pre"]
        rc, out, nb = evaluate(r, old)
        self.assertEqual(rc, 0, out)
        self.assertEqual(nb["t5_template_unavailable"], ["sensor.t"])
        rc, _, _ = evaluate(r, nb)
        self.assertEqual(rc, 0)

    def test_old_baseline_still_catches_a_nested_condition(self):
        r = good(); r["t4_nested_bare_condition"] = ["x"]
        old = {"state": "RUNNING", "entities": 10, "unavailable_or_unknown": 1}
        self.assertEqual(evaluate(r, old)[0], 1)


if __name__ == "__main__":
    unittest.main()
