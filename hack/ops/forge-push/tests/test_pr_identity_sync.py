#!/usr/bin/env python3
"""Tests for forge-identities.py pr-identity-sync (tsk-2026-12-22-102). Fake forge DB: no network, no kubectl.
Run: python3 -I hack/ops/forge-push/tests/test_pr_identity_sync.py
"""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

FP = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FP.parent / "lib"))
spec = importlib.util.spec_from_file_location("forge_identities", FP / "forge-identities.py")
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)

REPOS = ["VDHICT/a", "VDHICT/b", "VDHICT/c"]
SAFE = ("t", "t", "[10,1]", "null")
MAINS = {r.lower(): SAFE for r in REPOS}
UID, TID = 7, 3


def mk_tmp():
    """Temp dir honouring TMPDIR; falls back to a dir beside the tests when the default temp dir is not writable."""
    try:
        return pathlib.Path(tempfile.mkdtemp())
    except OSError:
        d = pathlib.Path(__file__).resolve().parent / ".tmp-work"
        d.mkdir(exist_ok=True)
        return pathlib.Path(tempfile.mkdtemp(dir=d))


@contextlib.contextmanager
def fake_token(purpose, scopes, *a, **k):
    yield "tok"


def pulls_api(state):
    def pod(tok, m, path, body=None):
        r = path[len("/repos/"):]
        return 200, json.dumps({"has_pull_requests": state.get(r)})
    return pod


def plan(team, rules, tok, mains=MAINS, repos=REPOS):
    return fi.plan_sync(repos, team, rules, UID, tok, mains, TID)


REAL_PULLS = ("test_pulls_off_sql", "test_dry_run_writes_nothing", "test_pulls_off_lists", "test_enable_pulls_on", "test_pulls_reversal")


def fake_sql(q):
    if "repo_unit" in q:
        return ""  # no repo has the pull-request unit
    return "vdhict/a"


class T(unittest.TestCase):
    def setUp(self):
        # the older pr-identity-sync tests have no pull-request unit in their fake forge: nothing is off there
        if not self._testMethodName.startswith(REAL_PULLS):
            for fn in ("pulls_off", "pulls_off_sql"):
                p = mock.patch.object(fi, fn, return_value=[])
                p.start()
                self.addCleanup(p.stop)
        # baseline isolation: no test may mint a real token or call the forge pod (tests patch their own on top)
        for name, new in (("temp_token", fake_token), ("pod_api", mock.Mock(side_effect=AssertionError("real forge call")))):
            pp = mock.patch.object(fi.fat, name, new)
            pp.start()
            self.addCleanup(pp.stop)

    def test_all_covered_is_empty(self):
        rules = {r.lower(): ("1", "[1,7]") for r in REPOS}
        p = plan({r.lower() for r in REPOS}, rules, {r.lower() for r in REPOS})
        self.assertEqual((p["team"], p["rule"], p["token"], p["no_rule"]), ([], [], [], []))

    def test_missing_only_added(self):
        rules = {"vdhict/a": ("1", "[1,7]"), "vdhict/b": ("2", "[1]"), "vdhict/c": ("3", "[]")}
        p = plan({"vdhict/a"}, rules, {"vdhict/a", "vdhict/b"})
        self.assertEqual(p["team"], ["vdhict/b", "vdhict/c"])
        self.assertEqual(p["rule"], [("vdhict/b", "2"), ("vdhict/c", "3")])
        self.assertEqual(p["token"], ["vdhict/c"])

    def test_no_rule_is_skipped_not_created(self):
        p = plan(set(), {}, set(), repos=["VDHICT/a"])
        self.assertEqual(p["rule"], [])
        self.assertEqual(p["no_rule"], ["vdhict/a"])

    def test_dry_run_writes_nothing(self):
        state = (7, 3, set(), set(), {"vdhict/a": ("1", "[1]")}, {"vdhict/a": SAFE})
        with mock.patch.object(fi, "read_sync_state", return_value=state), \
             mock.patch.object(fi, "REG", {"control_repo": "VDHICT/ctl", "keys": [
                 {"repo": "VDHICT/a", "status": "active"}, {"repo": "VDHICT/ctl", "status": "active"},
                 {"repo": "VDHICT/p", "status": "planned"}]}), \
             mock.patch.object(fi.fat, "sql", side_effect=fake_sql) as sq, \
             mock.patch.object(fi.fat, "restrict_to_repo", side_effect=AssertionError("write in dry run")), \
             mock.patch.object(fi.fat, "temp_token", side_effect=AssertionError("token minted in a dry run")) as tt, \
             mock.patch.object(fi.fat, "pod_api", side_effect=AssertionError("forge API call in a dry run")) as pa:
            p = fi.pr_sync(False)
        self.assertEqual(p["team"], ["vdhict/a"])  # control and planned repos are not in scope
        self.assertEqual(p["pulls"], ["vdhict/a"])
        self.assertFalse(tt.called)  # a dry run mints no token at all
        self.assertFalse(pa.called)
        self.assertTrue(all(c[0][0].lstrip().lower().startswith("select") for c in sq.call_args_list))  # database reads only

    def test_pulls_off_sql_lists_only_off_and_fails_closed(self):
        def sql(q):
            if "repo_unit" in q:
                return "vdhict/a"
            return "vdhict/a\nvdhict/b\nvdhict/c"
        with mock.patch.object(fi.fat, "sql", side_effect=sql):
            self.assertEqual(fi.pulls_off_sql(["VDHICT/a", "VDHICT/b", "VDHICT/c"]), ["vdhict/b", "vdhict/c"])
            with self.assertRaises(SystemExit):
                fi.pulls_off_sql(["VDHICT/zzz"])

    def test_pulls_off_lists_only_off_and_fails_closed(self):
        with mock.patch.object(fi.fat, "pod_api", side_effect=pulls_api({"VDHICT/a": True, "VDHICT/b": False, "VDHICT/c": None})):
            self.assertEqual(fi.pulls_off("t", REPOS), ["vdhict/b", "vdhict/c"])
        with mock.patch.object(fi.fat, "pod_api", return_value=(404, "")):
            with self.assertRaises(SystemExit):
                fi.pulls_off("t", ["VDHICT/a"])
        with mock.patch.object(fi.fat, "pod_api", return_value=(200, "not json")):
            with self.assertRaises(SystemExit):
                fi.pulls_off("t", ["VDHICT/a"])

    def test_enable_pulls_on_patches_then_reads_back_and_is_idempotent(self):
        state = {"VDHICT/b": False}
        patched = []

        def pod(tok, m, path, body=None):
            if m == "PATCH":
                patched.append((path, body))
                state[path[len("/repos/"):]] = True
                return 200, "{}"
            return 200, json.dumps({"has_pull_requests": state[path[len("/repos/"):]]})
        with mock.patch.object(fi.fat, "pod_api", side_effect=pod):
            fi.enable_pulls_on("t", ["VDHICT/b"])
            self.assertEqual(patched, [("/repos/VDHICT/b", {"has_pull_requests": True})])
            self.assertEqual(fi.pulls_off("t", ["VDHICT/b"]), [])
            fi.enable_pulls_on("t", [])  # nothing off: no write
        self.assertEqual(len(patched), 1)

    def test_enable_pulls_on_readback_mismatch_fails(self):
        def pod(tok, m, path, body=None):
            return 200, json.dumps({"has_pull_requests": False})
        with mock.patch.object(fi.fat, "pod_api", side_effect=pod):
            with self.assertRaises(SystemExit):
                fi.enable_pulls_on("t", ["VDHICT/b"])

    def test_pulls_reversal_is_written_before_the_patch(self):
        tmp = mk_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fake = tmp / "hack" / "ops" / "forge-push"
        fake.mkdir(parents=True)
        order = []
        with mock.patch.object(fi, "HERE", fake):
            j = fi.Journal("chg-p")

            def pod(tok, m, path, body=None):
                if m == "PATCH":
                    order.append("rb" if "rollback-pulls" in j.rb.read_text() else "NO-ROLLBACK-YET")
                    return 200, "{}"
                return 200, json.dumps({"has_pull_requests": bool(order)})
            with mock.patch.object(fi.fat, "pod_api", side_effect=pod):
                fi.enable_pulls_on("t", ["VDHICT/b"], j)
        self.assertEqual(order, ["rb"])

    def test_rollback_pulls_patches_false(self):
        calls = []
        with mock.patch.object(fi.fat, "temp_token", side_effect=fake_token), \
             mock.patch.object(fi.fat, "pod_api", side_effect=lambda t, m, p, b=None: calls.append((m, p, b)) or (200, "{}")):
            fi.rollback_pulls("vdhict/b")
        self.assertEqual(calls, [("PATCH", "/repos/vdhict/b", {"has_pull_requests": False})])

    # blocker 1: JSON-aware whitelist
    def test_wl_add_empty_list(self):
        self.assertEqual(fi.wl_add("[]", 7), "[7]")
        self.assertEqual(fi.wl_add("[10,1]", 7), "[10,1,7]")
        self.assertEqual(fi.wl_add("[10,7]", 7), "[10,7]")
        self.assertEqual(fi.wl_add("null", 7), "[7]")
        self.assertEqual(fi.wl_add("", 7), "[7]")

    def test_wl_remove(self):
        self.assertEqual(fi.wl_remove("[10,7,1]", 7), "[10,1]")
        self.assertEqual(fi.wl_remove("[7]", 7), "[]")
        self.assertEqual(fi.wl_remove("[10]", 7), "[10]")

    def test_malformed_raises_and_is_not_no_rule(self):
        for bad in ("[,7]", "{", "[1,\"x\"]", "5", "[true]"):
            with self.assertRaises(ValueError):
                fi.parse_wl(bad)
        p = plan(set(), {"vdhict/a": ("1", "[,7]")}, set(), repos=["VDHICT/a"])
        self.assertEqual(p["malformed"], ["vdhict/a"])
        self.assertEqual(p["no_rule"], [])

    def test_set_rule_wl_fails_closed_on_malformed(self):
        with mock.patch.object(fi.fat, "sql", return_value="[,7]") as m:
            with self.assertRaises(SystemExit):
                fi.set_rule_wl(5, lambda cur: fi.wl_add(cur, 7))
        self.assertEqual(m.call_count, 1)  # only the read, no write

    def test_set_rule_wl_fails_closed_on_readback_mismatch_and_cas_miss(self):
        calls = []

        def sql(q, write=False, **k):
            calls.append((q, write))
            if q.startswith("select"):
                return "[]" if len(calls) == 1 else "[9]"
            return "5"
        with mock.patch.object(fi.fat, "sql", side_effect=sql):
            with self.assertRaises(SystemExit):
                fi.set_rule_wl(5, lambda cur: fi.wl_add(cur, 7))
        self.assertIn("[7]", calls[1][0])
        with mock.patch.object(fi.fat, "sql", side_effect=lambda q, write=False, **k: "[]" if q.startswith("select") else ""):
            with self.assertRaises(SystemExit):
                fi.set_rule_wl(5, lambda cur: fi.wl_add(cur, 7))

    def test_set_rule_wl_ok_writes_valid_json(self):
        seen = []

        def sql(q, write=False, **k):
            seen.append(q)
            if q.startswith("select"):
                return "[]" if len(seen) == 1 else "[7]"
            return "5"
        with mock.patch.object(fi.fat, "sql", side_effect=sql):
            self.assertEqual(fi.set_rule_wl(5, lambda cur: fi.wl_add(cur, 7)), ("[]", "[7]"))
        self.assertNotIn("[,", " ".join(seen))

    # blocker 2: main protection gate
    def test_main_gate(self):
        self.assertTrue(fi.main_is_safe(SAFE, 7, 3))
        self.assertTrue(fi.main_is_safe(("t", "t", "null", "null"), 7, 3))
        self.assertFalse(fi.main_is_safe(None, 7, 3))
        self.assertFalse(fi.main_is_safe(("t", "f", "[10]", "null"), 7, 3))   # push not whitelist-only
        self.assertFalse(fi.main_is_safe(("t", "t", "[10,7]", "null"), 7, 3))  # forge-pr may push
        self.assertFalse(fi.main_is_safe(("t", "t", "[10]", "[3]"), 7, 3))     # team pr-write may push
        self.assertFalse(fi.main_is_safe(("t", "t", "[,7", "null"), 7, 3))     # malformed

    def test_repo_without_main_rule_is_skipped_and_not_granted(self):
        mains = {"vdhict/a": SAFE, "vdhict/c": ("t", "t", "[10,7]", "null")}  # b has no main rule, c lets forge-pr push
        rules = {r.lower(): ("1", "[1]") for r in REPOS}
        p = plan(set(), rules, set(), mains=mains)
        self.assertEqual(p["skip_main"], ["vdhict/b", "vdhict/c"])
        self.assertEqual(p["team"], ["vdhict/a"])
        self.assertEqual([r for r, _ in p["rule"]], ["vdhict/a"])
        self.assertEqual(p["token"], ["vdhict/a"])

    def test_dry_run_shows_skip_line(self):
        state = (7, 3, set(), set(), {"vdhict/a": ("1", "[1]")}, {})
        reg = {"control_repo": "VDHICT/ctl", "keys": [{"repo": "VDHICT/a", "status": "active"}]}
        out = io.StringIO()
        with mock.patch.object(fi, "read_sync_state", return_value=state), mock.patch.object(fi, "REG", reg), \
             contextlib.redirect_stdout(out):
            p = fi.pr_sync(False)
        self.assertIn("SKIP no main protection: vdhict/a", out.getvalue())
        self.assertEqual((p["team"], p["rule"], p["token"]), ([], [], []))

    # blocker 3: evidence and rollback before each mutation
    def _run_execute(self, fail_rule=False):
        tmp = mk_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        reg = {"control_repo": "VDHICT/ctl", "keys": [{"repo": "VDHICT/a", "status": "active"}]}
        st = {"team": set(), "tok": set(), "wl": "[]"}
        order = []

        def state():
            return (7, 3, set(st["team"]), set(st["tok"]), {"vdhict/a": ("11", st["wl"])}, {"vdhict/a": SAFE})

        def api(tok, m, p, b=None):
            order.append("team")
            st["team"].add("vdhict/a")
            return 204, None

        def set_rule(rid, fn):
            order.append("rule")
            if fail_rule:
                sys.exit("boom")
            old, new = st["wl"], fn(st["wl"])
            st["wl"] = new
            return old, new

        def restrict(*a):
            order.append("token")
            st["tok"].add("vdhict/a")

        class Tok:
            def __enter__(s):
                return "TOKENVALUE"

            def __exit__(s, *a):
                return False
        fake_here = tmp / "hack" / "ops" / "forge-push"
        fake_here.mkdir(parents=True)
        rb = {}
        real_note = fi.Journal.reversal

        def spy(self_, step, *args):
            real_note(self_, step, *args)
            rb["lines"] = open(self_.rb).read()
            order.append("rev:" + step)
        out = io.StringIO()
        with mock.patch.object(fi, "read_sync_state", side_effect=lambda r: state()), mock.patch.object(fi, "REG", reg), \
             mock.patch.object(fi, "read_main_rules", return_value={"vdhict/a": SAFE}), \
             mock.patch.object(fi, "HERE", fake_here), mock.patch.object(fi, "api", side_effect=api), \
             mock.patch.object(fi, "set_rule_wl", side_effect=set_rule), mock.patch.object(fi.fat, "restrict_to_repo", side_effect=restrict), \
             mock.patch.object(fi.fat, "temp_token", return_value=Tok()), mock.patch.object(fi.Journal, "reversal", spy), \
             contextlib.redirect_stdout(out):
            try:
                fi.pr_sync(True, "chg-x")
                err = None
            except SystemExit as e:
                err = e
        return tmp, order, rb, out.getvalue(), err

    def test_execute_writes_reversal_before_each_mutation(self):
        tmp, order, rb, out, err = self._run_execute()
        self.assertIsNone(err)
        self.assertEqual(order, ["rev:rollback-team", "team", "rev:rollback-rule", "rule", "rev:rollback-token", "token"])
        ev = next((tmp / "ops" / "evidence").iterdir())
        self.assertTrue(ev.name.startswith("chg-x-2"))
        sh = ev / "rollback-pr-identity-sync.sh"
        self.assertTrue(os.access(sh, os.X_OK))
        text = sh.read_text()
        for step in ("rollback-team 3 vdhict/a", "rollback-rule 11 7", "rollback-token vdhict/a"):
            self.assertIn(step, text)
        self.assertNotIn("TOKENVALUE", out + text + (ev / "journal.log").read_text())

    def test_execute_stops_and_keeps_rollback_when_a_step_fails(self):
        tmp, order, rb, out, err = self._run_execute(fail_rule=True)
        self.assertIsNotNone(err)
        self.assertNotIn("token", order)  # no mutation after the failure
        self.assertIn("rollback-rule 11 7", rb["lines"])  # reversal already on disk

    def test_final_check_fails_when_main_protection_lost_after_grants(self):
        calls = {"n": 0}
        unsafe = {"vdhict/a": (SAFE[0], SAFE[1], json.dumps([10, UID]), "null")}

        def mains():
            calls["n"] += 1
            return {"vdhict/a": SAFE} if calls["n"] == 1 else unsafe  # safe at the per-repo gate, lost later
        tmp = mk_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        reg = {"control_repo": "VDHICT/ctl", "keys": [{"repo": "VDHICT/a", "status": "active"}]}
        st = {"team": set(), "tok": set(), "wl": "[]"}

        def state():
            return (7, 3, set(st["team"]), set(st["tok"]), {"vdhict/a": ("11", st["wl"])}, {"vdhict/a": SAFE})
        fake = tmp / "hack" / "ops" / "forge-push"
        fake.mkdir(parents=True)

        class Tok:
            def __enter__(s):
                return "X"

            def __exit__(s, *a):
                return False
        with mock.patch.object(fi, "read_sync_state", side_effect=lambda r: state()), mock.patch.object(fi, "REG", reg), \
             mock.patch.object(fi, "read_main_rules", side_effect=mains), mock.patch.object(fi, "HERE", fake), \
             mock.patch.object(fi, "api", return_value=(204, None)), \
             mock.patch.object(fi, "set_rule_wl", return_value=("[]", "[7]")), \
             mock.patch.object(fi.fat, "restrict_to_repo"), mock.patch.object(fi.fat, "temp_token", return_value=Tok()), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                fi.pr_sync(True, "chg-z")
        self.assertIn("main protection lost", str(cm.exception))
        self.assertIn("rollback-pr-identity-sync.sh", str(cm.exception))

    def test_malformed_sql_rows_fail_closed(self):
        with mock.patch.object(fi.fat, "sql", return_value="vdhict/a|1|[1|7]"):  # delimiter inside whitelist
            with self.assertRaises(SystemExit):
                fi.split_rows(fi.fat.sql("x"), 3, "`**` rule")
        with mock.patch.object(fi.fat, "sql", return_value="|".join(["vdhict/a", SAFE[0], SAFE[1], "[1]"])):
            with self.assertRaises(SystemExit):
                fi.read_main_rules()
        self.assertEqual(fi.split_rows("a|1|[]\n\nb|2|[3]", 3, "x"), [["a", "1", "[]"], ["b", "2", "[3]"]])

    def test_evidence_dir_never_overwritten(self):
        tmp = mk_tmp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fake = tmp / "hack" / "ops" / "forge-push"
        fake.mkdir(parents=True)
        import datetime
        now = datetime.datetime(2026, 12, 22, 1, 2, 3, tzinfo=datetime.timezone.utc)
        with mock.patch.object(fi, "HERE", fake):
            j1 = fi.Journal("chg-y", now)
            with self.assertRaises(FileExistsError):
                fi.Journal("chg-y", now)
        self.assertTrue(j1.dir.name.endswith("20261222T010203Z"))

    def test_rollback_rule_and_token(self):
        seen = []

        def sql(q, write=False, **k):
            seen.append(q)
            return ("[10,7]" if len(seen) == 1 else "[10]") if q.startswith("select") else "5"
        with mock.patch.object(fi.fat, "sql", side_effect=sql):
            fi.rollback_rule(5, 7)
        self.assertIn("[10]", seen[1])


if __name__ == "__main__":
    unittest.main(verbosity=1)
