#!/usr/bin/env python3
"""Tests for create-wave2-repo.py main rule at create (tsk-2026-12-22-135). Fake forge API: no network, no kubectl.
Run: python3 -I hack/ops/tests/test_create_wave2_repo_lock.py
"""
import importlib.util
import pathlib
import sys
import unittest
from unittest import mock

OPS = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("create_wave2_repo", OPS / "create-wave2-repo.py")
cw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cw)


class Forge:
    def __init__(self, ignore_merge=False, post_code=201):
        self.rules, self.calls, self.ignore_merge, self.post_code = {}, [], ignore_merge, post_code

    def api(self, tok, method, path, body=None):
        self.calls.append((method, path, body))
        repo = path.split("/branch_protections")[0]
        if method == "POST":
            rule = dict(body)
            if self.ignore_merge:
                rule.update(enable_merge_whitelist=False, merge_whitelist_usernames=None, merge_whitelist_teams=None)
            if self.post_code in (200, 201):
                self.rules[(repo, body["rule_name"])] = rule
            return self.post_code, None
        name = path.rsplit("/", 1)[1]
        r = self.rules.get((repo, name))
        return (200, r) if r else (404, None)


class MainRuleAtCreate(unittest.TestCase):
    def run_rule(self, forge, **kw):
        with mock.patch.object(cw.grant, "api", forge.api):
            return cw.main_rule("tok", "VDHICT/new", **kw)

    def test_merge_lock_shape_default(self):
        f = Forge()
        self.assertTrue(self.run_rule(f))
        body = f.calls[0][2]
        self.assertEqual(body["rule_name"], "main")
        self.assertIs(body["enable_merge_whitelist"], True)
        self.assertEqual(body["merge_whitelist_usernames"], [])
        self.assertEqual(body["merge_whitelist_teams"], [])
        self.assertNotIn("push_whitelist_usernames", body)  # push stays open for the bundle's root commit
        self.assertEqual(cw.fi.MERGE_LOCKED, {k: body[k] for k in cw.fi.MERGE_FIELDS})  # same constant as the merge-lock step

    def test_close_push_shape(self):
        f = Forge()
        self.assertTrue(self.run_rule(f, close_push=True))
        body = f.calls[0][2]
        self.assertEqual(body["push_whitelist_usernames"], [])
        self.assertIs(body["push_whitelist_deploy_keys"], True)
        self.assertIs(body["enable_merge_whitelist"], True)

    def test_fails_closed_when_forge_ignores_merge_fields(self):
        self.assertFalse(self.run_rule(Forge(ignore_merge=True)))

    def test_fails_when_post_rejected(self):
        self.assertFalse(self.run_rule(Forge(post_code=422)))

    def test_lock_matches_merge_lock_plan(self):
        f = Forge()
        self.run_rule(f)
        rule = dict(f.rules[("/repos/VDHICT/new", "main")], push_whitelist_teams=[])
        self.assertEqual(cw.fi.plan_merge_lock("VDHICT/new", rule)[0], "noop")


if __name__ == "__main__":
    unittest.main()
