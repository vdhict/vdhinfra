"""chg-2026-12-08-006 F7 protect script, Argus conditions C1-C4 (review 20261218T043335Z). Offline: fake SQL, fake
kubectl output, fake API; nothing touches the forge, the cluster, opslog or pka-alert, and no token exists.
Run: python3 hack/ops/tests/test_chg_2026_12_08_006_f7.py"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as um

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("f7", os.path.join(HERE, "..", "chg-2026-12-08-006-f7-protect.py"))
f7 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f7)

T0 = 1797580800          # an apply time; everything below is relative to it
ORG_UID = "2"


def vault_row(**over):
    r = dict(zip(f7.PB_COLS, f7.VAULT_RULE_PRE.split("|")))
    r.update(over)
    return r


class FakeSQL:
    """Answers the statements the script sends; records writes. branch_left = main/** rows after a DELETE."""

    def __init__(self, branch_left="0", raise_on=None):
        self.writes, self.reads = [], []
        self.branch_left, self.raise_on = branch_left, raise_on

    def __call__(self, stmt, write=False):
        (self.writes if write else self.reads).append(stmt)
        if self.raise_on and self.raise_on in stmt:
            raise subprocess.CalledProcessError(1, ["psql"])
        if "FROM \"user\" WHERE lower_name='vdhict'" in stmt:
            return ORG_UID
        if "count(*) FROM protected_branch" in stmt and "branch_name IN" in stmt:
            return self.branch_left
        if "count(*) FROM access_token" in stmt:
            return "0"
        if "count(*)" in stmt:
            return "0"
        return ""


def write_result(d, **over):
    res = {"chg": f7.CHG, "ts": "x", "applied_unix": T0, "exchange_branch_ids": ["59", "60"], "exchange_tag_ids": ["43"],
           "vault_rule_id": "4"}
    res.update(over)
    p = os.path.join(d, "f7-apply-result-test-%d.json" % len(os.listdir(d)))
    with open(p, "w") as f:
        json.dump(res, f)
    return p


class C1Verify(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="f7-test-")
        self.fsql = FakeSQL()
        self.notes = []
        self.p = [um.patch.object(f7, "sql", self.fsql),
                  um.patch.object(f7, "notify", lambda ev, s, r: self.notes.append((ev, s)))]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def run_verify(self, events, forge_lines):
        logs = "\n".join(forge_lines)
        with um.patch.object(f7, "wire_events", return_value=events), um.patch.object(f7, "kc", return_value=logs):
            return f7.verify(self.d, write_result(self.d))

    def test_forge_pattern_matches_only_main_refusal_by_key_identity(self):
        lines = [
            "W Forbidden: Branch: main in 21:VDHICT/cluster-wires-exchange is protected from force push",
            "W Forbidden: Branch: main in 21:VDHICT/cluster-wires-exchange is protected from deletion",
            "W Forbidden: User 3 is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange",
            "W Forbidden: User %s is not allowed to push to protected branch: probe/x in 21:VDHICT/cluster-wires-exchange" % ORG_UID,
            "W Forbidden: User %s is not allowed to push to protected branch: main in 20:VDHICT/cluster-wires" % ORG_UID,
            "W Forbidden: Tag t1 in 21:VDHICT/cluster-wires-exchange is protected",
            "W Forbidden: User %s is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange" % ORG_UID,
        ]
        with um.patch.object(f7, "kc", return_value="\n".join(lines)):
            got = f7.forge_main_refusals(T0, ORG_UID)
        self.assertEqual(got, [lines[-1]])

    def test_other_refusals_with_a_published_run_pass_without_writes(self):
        rc = self.run_verify([("wire-a-1", "exchange_published", "")], [
            "W Forbidden: Branch: main in 21:VDHICT/cluster-wires-exchange is protected from force push",
            "W Forbidden: User 3 is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.fsql.writes, [])
        self.assertEqual(self.notes, [])

    def test_wire_rejected_and_forge_refusal_removes_only_main_and_glob_rules(self):
        rc = self.run_verify([("wire-a-2", "exchange_publish_failed", "RuntimeError")], [
            "W Forbidden: User %s is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange" % ORG_UID])
        self.assertEqual(rc, 1)   # rolled back and restored = 1; not restored = 4 (C2)
        self.assertEqual(len(self.fsql.writes), 1)
        w = self.fsql.writes[0]
        self.assertIn("DELETE FROM protected_branch WHERE repo_id=21 AND branch_name IN ('main','**') AND id IN (59,60)", w)
        self.assertFalse(any("protected_tag" in s or "UPDATE" in s or "repo_id=22" in s for s in self.fsql.writes))
        self.assertEqual([n[0] for n in self.notes], ["rolled_back"])

    def test_wire_failure_without_forge_refusal_is_unconfirmed_no_rollback(self):
        rc = self.run_verify([("wire-b-1", "exchange_publish_failed", "RuntimeError")], [])
        self.assertEqual(rc, 5)
        self.assertEqual(self.fsql.writes, [])
        self.assertEqual([n[0] for n in self.notes], ["requested"])

    def test_network_failure_reason_does_not_roll_back(self):
        rc = self.run_verify([("wire-b-1", "exchange_publish_failed", "CalledProcessError")], [
            "W Forbidden: User %s is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange" % ORG_UID])
        self.assertEqual(rc, 5)
        self.assertEqual(self.fsql.writes, [])

    def test_pending(self):
        self.assertEqual(self.run_verify([], []), 2)
        self.assertEqual(self.fsql.writes, [])

    def test_wire_events_real_job_shape_envfrom_configmap(self):
        """Argus C6: shape of a live mypka wire Job (read 2026-12-18, shape only, no values): container "wire", no
        env, WIRE_EXCHANGE via envFrom configMapRef, ownerReferences CronJob. Selected by its exchange_* events."""
        def job(name, ts):
            return {"metadata": {"name": name, "creationTimestamp": ts,
                                 "ownerReferences": [{"apiVersion": "batch/v1", "kind": "CronJob", "name": name.rsplit("-", 1)[0],
                                                      "controller": True, "blockOwnerDeletion": True, "uid": "u"}]},
                    "spec": {"template": {"spec": {"containers": [{"name": "wire", "envFrom": [{"configMapRef": {"name": "cm"}}]}]}}}}
        jobs = {"items": [job("wire-a-old", "2026-12-01T06:35:00Z"),        # before apply: not read
                          job("wire-b-29001", "2027-12-01T06:15:00Z"),      # after apply, published
                          job("wire-c-29002", "2027-12-01T06:35:00Z"),      # after apply, push refused
                          job("wire-d-29003", "2027-12-01T07:00:00Z")]}     # after apply, no exchange (sync-only)
        logs = {"job/wire-b-29001": [{"svc": "wire-run", "event": "step_end", "exit": 0},
                                     {"svc": "wire-run", "event": "exchange_published", "files": 2, "markers": 0}],
                "job/wire-c-29002": [{"svc": "wire-run", "event": "exchange_publish_failed", "reason": "RuntimeError", "markers": 0}],
                "job/wire-d-29003": [{"svc": "wire-run", "event": "seed_skipped", "reason": "no exchange"}]}
        calls = []

        def kube(ns, *a):
            calls.append((ns,) + a)
            if a[0] == "get":
                return json.dumps(jobs)
            return "\n".join(["not json"] + [json.dumps(x) for x in logs[a[1]]])
        with um.patch.object(f7, "kube", kube):
            ev = f7.wire_events(T0)
        self.assertEqual(ev, [("wire-b-29001", "exchange_published", ""), ("wire-c-29002", "exchange_publish_failed", "RuntimeError")])
        self.assertNotIn(("mypka", "logs", "job/wire-a-old", "-c", "wire"), calls)
        # and verify on top of that shape: one published + one refused without forge corroboration = unconfirmed
        with um.patch.object(f7, "kube", kube), um.patch.object(f7, "kc", return_value=""):
            self.assertEqual(f7.verify(self.d, write_result(self.d)), 5)
        self.assertEqual(self.fsql.writes, [])


class C2ExitCodes(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="f7-test-")

    def test_verify_passes_4_through(self):
        fsql = FakeSQL(branch_left="1")
        with um.patch.object(f7, "sql", fsql), um.patch.object(f7, "notify", lambda *a: None), \
                um.patch.object(f7, "wire_events", return_value=[("s", "exchange_publish_failed", "RuntimeError")]), \
                um.patch.object(f7, "kc", return_value="Forbidden: User %s is not allowed to push to protected branch: main in 21:VDHICT/cluster-wires-exchange" % ORG_UID):
            self.assertEqual(f7.verify(self.d, write_result(self.d)), 4)

    def test_apply_passes_4_through(self):
        with self.apply_env(check_raises=False, rollback_rc=4):
            self.assertEqual(f7.apply(self.d, "sheijden"), 4)

    def test_apply_restored_is_1(self):
        with self.apply_env(check_raises=False, rollback_rc=0):
            self.assertEqual(f7.apply(self.d, "sheijden"), 1)

    def apply_env(self, check_raises, rollback_rc, id_read_raises=False):
        self.rolled = []
        fsql = FakeSQL()

        def check(*a):
            if check_raises:
                raise subprocess.CalledProcessError(1, ["psql"])
            return False, [], []

        def pb_rows(where):
            if where.startswith("repo_id=21"):
                if id_read_raises:
                    raise subprocess.CalledProcessError(1, ["psql"])
                return [{"id": "59"}, {"id": "60"}]
            return [vault_row()]

        def rb(scratch, rpath):
            self.rolled.append(json.load(open(rpath)))
            return rollback_rc
        ps = [um.patch.object(f7, "precheck", return_value=(True, vault_row())), um.patch.object(f7, "sql", fsql),
              um.patch.object(f7, "with_token", lambda scopes, fn: fn(lambda *a: (201, {}), None)),
              um.patch.object(f7, "check_f7_1", check), um.patch.object(f7, "pb_rows", pb_rows),
              um.patch.object(f7, "pt_rows", lambda where: [{"id": "43"}]), um.patch.object(f7, "rollback", rb),
              um.patch.object(f7, "notify", lambda *a: None)]
        return _Many(ps)


class _Many:
    def __init__(self, ps):
        self.ps = ps

    def __enter__(self):
        for p in self.ps:
            p.start()

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()


class C3Revoke(unittest.TestCase):
    def test_deletes_are_scoped_to_uid_1(self):
        fsql = FakeSQL()
        api_calls = []
        with um.patch.object(f7, "sql", fsql), um.patch.object(f7, "Api", lambda tok: (lambda *a: api_calls.append(a) or (401, None))):
            f7.revoke("chg-2026-12-08-006-f7-x", "dummy")
        self.assertEqual(len(fsql.writes), 2)
        self.assertTrue(all("name='chg-2026-12-08-006-f7-x' AND uid=1" in w for w in fsql.writes))
        self.assertEqual(api_calls, [("GET", "/user")])

    def test_sql_error_still_reaches_401_check_and_exits_3(self):
        fsql = FakeSQL(raise_on="DELETE FROM access_token ")
        api_calls = []
        with um.patch.object(f7, "sql", fsql), um.patch.object(f7, "Api", lambda tok: (lambda *a: api_calls.append(a) or (200, None))):
            with self.assertRaises(SystemExit) as cm:
                f7.revoke("chg-2026-12-08-006-f7-x", "dummy")
        self.assertEqual(cm.exception.code, 3)
        self.assertEqual(api_calls, [("GET", "/user")])

    def test_count_error_exits_3_even_with_401(self):
        fsql = FakeSQL(raise_on="count(*) FROM access_token")
        with um.patch.object(f7, "sql", fsql), um.patch.object(f7, "Api", lambda tok: (lambda *a: (401, None))):
            with self.assertRaises(SystemExit) as cm:
                f7.revoke("n", "dummy")
        self.assertEqual(cm.exception.code, 3)


class C4ResultJson(C2ExitCodes):
    def test_readback_exception_still_writes_ids_and_rolls_back(self):
        with self.apply_env(check_raises=True, rollback_rc=0):
            rc = f7.apply(self.d, "sheijden")
        self.assertEqual(rc, 1)
        res = [f for f in os.listdir(self.d) if f.startswith("f7-apply-result-")]
        self.assertEqual(len(res), 1)
        self.assertEqual(json.load(open(os.path.join(self.d, res[0])))["exchange_branch_ids"], ["59", "60"])
        self.assertEqual(self.rolled[0]["exchange_tag_ids"], ["43"])

    def test_id_read_failure_leaves_none_and_rollback_takes_all_repo_rows(self):
        with self.apply_env(check_raises=True, rollback_rc=0, id_read_raises=True):
            f7.apply(self.d, "sheijden")
        self.assertIsNone(self.rolled[0]["exchange_branch_ids"])
        fsql = FakeSQL()
        fsql_rows = {"protected_branch": "59\n60", "protected_tag": "43"}

        def sql(stmt, write=False):
            for t, v in fsql_rows.items():
                if stmt == "SELECT id FROM %s WHERE repo_id=21" % t:
                    return v
            return fsql(stmt, write)
        p = write_result(self.d, exchange_branch_ids=None, exchange_tag_ids=None)
        with um.patch.object(f7, "sql", sql), um.patch.object(f7, "pb_rows", lambda w: [vault_row()]):
            self.assertEqual(f7.rollback(self.d, p), 0)
        self.assertIn("DELETE FROM protected_branch WHERE repo_id=21 AND id IN (59,60)", fsql.writes)
        self.assertIn("DELETE FROM protected_tag WHERE repo_id=21 AND id IN (43)", fsql.writes)


class Notify(unittest.TestCase):
    def test_opslog_and_silent_pka_alert_calls(self):
        seen = []
        with um.patch.object(f7.subprocess, "run", lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0)):
            f7.notify("rolled_back", "x", "/s/f7-apply-result-1.json")
        self.assertEqual(seen[0][:6], [f7.OPSLOG, "change", "event", f7.CHG, "rolled_back", "--actor"])
        self.assertEqual(seen[1][:2], [f7.PKA_ALERT, "forge-protect"])
        self.assertNotIn("--priority", " ".join(seen[1]))


if __name__ == "__main__":
    unittest.main(verbosity=1)
