#!/usr/bin/env python3
"""Tests for forge-identities.py merge-lock (tsk-2026-12-22-103). Fake forge API: no network, no kubectl.
Run: python3 -I hack/ops/forge-push/tests/test_merge_lock.py
"""
import contextlib
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

FP = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FP.parent / "lib"))
spec = importlib.util.spec_from_file_location("forge_identities", FP / "forge-identities.py")
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)

OPEN = {"rule_name": "main", "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": ["sheijden"],
        "push_whitelist_teams": [], "push_whitelist_deploy_keys": True, "required_approvals": 0,
        "enable_merge_whitelist": False, "merge_whitelist_usernames": None, "merge_whitelist_teams": None}


@contextlib.contextmanager
def fake_token(purpose, scopes, *a, **k):
    fake_token.scopes.append(scopes)
    yield "tok"


fake_token.scopes = []


class Forge:
    """repo -> rule dict (or None); records every call."""
    def __init__(self, rules, ignore_patch=False):
        self.rules = rules
        self.calls = []
        self.ignore_patch = ignore_patch

    def api(self, tok, m, path, body=None):
        self.calls.append((m, path, body))
        repo = path.split("/repos/")[1].split("/branch_protections")[0]
        rule = self.rules.get(repo)
        if m == "GET":
            return (404, None) if rule is None else (200, dict(rule))
        if m == "PATCH":
            if not self.ignore_patch:
                rule.update(body)
            return 200, dict(rule)
        raise AssertionError(m)


class T(unittest.TestCase):
    def setUp(self):
        fake_token.scopes = []
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = mock.patch.dict(os.environ, {"FORGE_EVIDENCE_DIR": str(self.tmp)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.tok = mock.patch.object(fi.fat, "temp_token", side_effect=fake_token)
        self.tok.start()
        self.addCleanup(self.tok.stop)

    def run_ml(self, forge, ex, repos):
        with mock.patch.object(fi, "api", side_effect=forge.api), contextlib.redirect_stdout(open(os.devnull, "w")):
            return fi.merge_lock(ex, repos)

    def test_plan_cases(self):
        self.assertEqual(fi.plan_merge_lock("r", None)[0], "skip")
        self.assertEqual(fi.plan_merge_lock("r", dict(OPEN))[0], "lock")
        locked = dict(OPEN, enable_merge_whitelist=True, merge_whitelist_usernames=[], merge_whitelist_teams=None)
        self.assertEqual(fi.plan_merge_lock("r", locked)[0], "noop")
        self.assertEqual(fi.plan_merge_lock("r", dict(OPEN, enable_merge_whitelist=True, merge_whitelist_usernames=["pka-forge-pr"]))[0], "lock")
        self.assertEqual(fi.plan_merge_lock("r", dict(OPEN, push_whitelist_usernames=["pka-forge-pr"]))[0], "skip")
        self.assertEqual(fi.plan_merge_lock("r", dict(OPEN, push_whitelist_teams=["pr-write"]))[0], "skip")

    def test_dry_run_reads_the_database_and_mints_no_token(self):
        rows = {"merge": "v/a|[1]|null|f|null|null\nv/c|[1]|null|t|[]|null"}
        def sql(q):
            if "protected_branch" in q:
                return rows["merge"]
            return "7" if "user" in q and "team" not in q else "3"
        with mock.patch.object(fi.fat, "sql", side_effect=sql), mock.patch.object(fi, "api", side_effect=AssertionError("API in dry run")), \
             contextlib.redirect_stdout(open(os.devnull, "w")):
            plans = fi.merge_lock(False, ["V/a", "V/b", "V/c"])
        self.assertEqual([p[2] for p in plans], ["lock", "skip", "noop"])
        self.assertEqual(fake_token.scopes, [])  # no token minted
        self.assertEqual(list(self.tmp.iterdir()), [])  # no evidence in a dry run

    def test_sql_rule_names_forge_pr_and_pr_write_in_push_lists(self):
        def sql(q):
            if "protected_branch" in q:
                return "v/a|[7]|[3]|f|null|null"
            return "7" if "user" in q and "team" not in q else "3"
        with mock.patch.object(fi.fat, "sql", side_effect=sql):
            r = fi.read_main_rules_sql()["v/a"]
        self.assertEqual((r["push_whitelist_usernames"], r["push_whitelist_teams"]), ([fi.PR_USER], ["pr-write"]))
        self.assertEqual(fi.plan_merge_lock("v/a", r)[0], "skip")

    def test_dry_run_invalid_rule_is_fatal_and_missing_ids_fail_closed(self):
        with mock.patch.object(fi, "read_main_rules_sql", return_value={"v/a": {"push_whitelist_usernames": []}}), \
             contextlib.redirect_stdout(open(os.devnull, "w")):
            with self.assertRaises(SystemExit):
                fi.merge_lock(False, ["V/a"])
        with mock.patch.object(fi.fat, "sql", return_value=""):
            with self.assertRaises(SystemExit):
                fi.read_main_rules_sql()

    def test_readback_missing_fields_fails_closed(self):
        with self.assertRaises(SystemExit):
            fi.merge_state_strict({"enable_merge_whitelist": True}, "x")
        self.assertEqual(fi.merge_state_strict(dict(OPEN), "x"), fi.merge_state(OPEN))

    def test_rule_without_merge_fields_is_skipped_not_snapshotted(self):
        bare = {k: v for k, v in OPEN.items() if k not in fi.MERGE_FIELDS}
        self.assertEqual(fi.plan_merge_lock("r", bare)[0], "invalid")
        f = Forge({"V/a": dict(OPEN), "V/b": bare})
        with self.assertRaises(SystemExit):  # fatal for the whole run, before any write, so create-deploy-key stops too
            self.run_ml(f, True, ["V/a", "V/b"])
        self.assertEqual([c for c in f.calls if c[0] == "PATCH"], [])
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_execute_locks_snapshots_and_reads_back(self):
        f = Forge({"V/a": dict(OPEN), "V/b": None, "V/c": dict(OPEN, enable_merge_whitelist=True, merge_whitelist_usernames=[], merge_whitelist_teams=[])})
        self.run_ml(f, True, ["V/a", "V/b", "V/c"])
        self.assertEqual(f.rules["V/a"]["enable_merge_whitelist"], True)
        self.assertEqual(f.rules["V/a"]["merge_whitelist_usernames"], [])
        self.assertIsNone(f.rules["V/b"])  # never created
        patches = [c for c in f.calls if c[0] == "PATCH"]
        self.assertEqual([c[1] for c in patches], ["/repos/V/a/branch_protections/main"])  # c was a noop
        self.assertEqual(set(patches[0][2]), set(fi.MERGE_FIELDS))  # only merge fields, no push field
        d = next(self.tmp.iterdir())
        snap = d / "merge-lock-before-v_a.json"
        self.assertEqual(stat.S_IMODE(snap.stat().st_mode), 0o600)
        self.assertEqual(json.load(open(snap))["rule"]["push_whitelist_usernames"], ["sheijden"])
        rb = d / "rollback-merge-lock.sh"
        self.assertTrue(os.access(rb, os.X_OK))
        self.assertIn("rollback-merge-lock V/a", rb.read_text())

    def test_readback_mismatch_fails_closed_and_names_the_rollback(self):
        f = Forge({"V/a": dict(OPEN), "V/b": dict(OPEN)}, ignore_patch=True)
        with self.assertRaises(SystemExit) as cm:
            self.run_ml(f, True, ["V/a", "V/b"])
        self.assertIn("rollback-merge-lock.sh", str(cm.exception))
        self.assertEqual(len([c for c in f.calls if c[0] == "PATCH"]), 1)  # stopped at the first failure

    def test_push_field_change_is_caught(self):
        class Bad(Forge):
            def api(s, tok, m, path, body=None):
                if m == "PATCH":
                    s.rules["V/a"]["push_whitelist_usernames"] = ["pka-forge-pr"]
                return super().api(tok, m, path, body)
        with self.assertRaises(SystemExit):
            self.run_ml(Bad({"V/a": dict(OPEN)}), True, ["V/a"])

    def test_unreadable_rule_fails_closed(self):
        with mock.patch.object(fi, "api", return_value=(403, None)), self.assertRaises(SystemExit):
            fi.read_main_rule_api("t", "V/a")

    def test_rollback_restores_the_snapshot_and_is_idempotent(self):
        f = Forge({"V/a": dict(OPEN, merge_whitelist_usernames=["x"], enable_merge_whitelist=True)})
        self.run_ml(f, True, ["V/a"])
        self.assertEqual(f.rules["V/a"]["merge_whitelist_usernames"], [])
        snap = next(self.tmp.iterdir()) / "merge-lock-before-v_a.json"
        with mock.patch.object(fi, "api", side_effect=f.api), contextlib.redirect_stdout(open(os.devnull, "w")):
            fi.rollback_merge_lock("V/a", str(snap))
            fi.rollback_merge_lock("V/a", str(snap))
        self.assertEqual(fi.merge_state(f.rules["V/a"]), {"enable_merge_whitelist": True, "merge_whitelist_usernames": ["x"], "merge_whitelist_teams": []})

    def test_rollback_refuses_a_foreign_snapshot(self):
        p = self.tmp / "s.json"
        p.write_text(json.dumps({"repo": "V/other", "restore": {}}))
        with self.assertRaises(SystemExit):
            fi.rollback_merge_lock("V/a", str(p))


if __name__ == "__main__":
    unittest.main(verbosity=1)
