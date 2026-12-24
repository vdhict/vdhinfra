#!/usr/bin/env python3
"""Tests for forge_main_lock.py and its hook in create-deploy-key.py (tsk-2026-12-20-511). A fake forge: no network, no
kubectl, no real token. Run: python3 -I hack/ops/forge-push/tests/test_forge_main_lock.py
"""
import importlib.util
import json
import os
import shutil
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
FP = HERE.parent
sys.path.insert(0, str(FP.parent / "lib"))
sys.path.insert(0, str(FP))
import forge_main_lock as fml  # noqa: E402


class FakeForge:
    """Rules per repo + deploy keys; mimics the Forgejo answers lock_main relies on."""
    def __init__(self, rules=None, keys=()):
        self.rules = dict(rules or {})
        self.keys = set(keys)
        self.calls = []
        self.sheijden_always = False  # e.g. owner/admin rights that bypass the rule: user_can_push stays True
        self.ignore_patch = False  # a forge that answers 200 but changes nothing: the readback must catch it

    def sql(self, q, write=False, role="primary"):
        if "count(*) FROM deploy_key" in q:
            repo = q.split("='")[1].split("'")[0]
            return "1" if repo in self.keys else "0"
        return "10,11|true|true"

    def pod_api(self, tok, method, path, body=None, sudo=None):
        self.calls.append((method, path, body))
        repo = path.split("/repos/")[1].split("/branch")[0].split("/branches")[0]
        if path.endswith("/branches/main"):
            r = self.rules.get(repo)
            can = True if not r else (tok == "adm" or "sheijden" in r["push_whitelist_usernames"])
            if self.sheijden_always:
                return 200, json.dumps({"user_can_push": True})
            return 200, json.dumps({"user_can_push": can and not (r and not r["push_whitelist_usernames"] and tok != "dk")})
        if path.endswith("/branch_protections/main"):
            if method == "GET":
                return (200, json.dumps(self.rules[repo])) if repo in self.rules else (404, "{}")
            if method == "PATCH":
                if not self.ignore_patch:
                    self.rules[repo].update(body)
                return 200, "{}"
            if method == "DELETE":
                self.rules.pop(repo)
                return 204, ""
        if path.endswith("/branch_protections") and method == "POST":
            self.rules[repo] = {k: v for k, v in body.items()}
            return 201, "{}"
        raise AssertionError((method, path))


OLD = {"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": ["sheijden", "admforgejo"],
       "push_whitelist_deploy_keys": True}


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = pathlib.Path(self.tmp) / "prior.json"
        self.p = [mock.patch.object(fml, "STATE", self.state)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def use(self, forge):
        for name in ("sql", "pod_api"):
            p = mock.patch.object(fml.fat, name, getattr(forge, name))
            p.start()
            self.p.append(p)

    def test_patch_shape_and_readback(self):
        f = FakeForge({"V/a": dict(OLD)}, keys={"v/a"})
        self.use(f)
        res = fml.lock_main("V/a", "adm", "sh")
        patch = [c for c in f.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2], fml.LOCK_FIELDS)
        self.assertEqual(res["rule_users"], [])
        self.assertIs(res["sheijden_user_can_push"], False)

    def test_refuses_repo_without_key_and_changes_nothing(self):
        f = FakeForge({"V/b": dict(OLD)}, keys=set())
        self.use(f)
        with self.assertRaises(fml.LockError):
            fml.lock_main("V/b", "adm", "sh")
        self.assertEqual([c for c in f.calls if c[0] in ("PATCH", "POST", "DELETE")], [])
        self.assertFalse(self.state.exists())

    def test_no_rule_creates_one_with_admins_applied(self):
        f = FakeForge({}, keys={"v/c"})
        self.use(f)
        fml.lock_main("V/c", "adm", "sh")
        self.assertTrue(f.rules["V/c"]["apply_to_admins"])
        self.assertEqual(f.rules["V/c"]["rule_name"], "main")
        fml.undo_main("V/c", "adm")  # prior None: the rule made by the lock is removed again
        self.assertNotIn("V/c", f.rules)

    def test_readback_fails_when_forge_ignores_patch(self):
        f = FakeForge({"V/d": dict(OLD)}, keys={"v/d"})
        f.ignore_patch = True
        self.use(f)
        with self.assertRaises(fml.LockError) as cm:  # seen failing: without the readback this passed silently
            fml.lock_main("V/d", "adm", "sh")
        self.assertIn("READBACK", str(cm.exception))

    def test_readback_fails_when_sheijden_can_still_push(self):
        f = FakeForge({"V/i": dict(OLD)}, keys={"v/i"})
        f.sheijden_always = True
        self.use(f)
        with self.assertRaises(fml.LockError):
            fml.lock_main("V/i", "adm", "sh")

    def test_snapshot_first_wins_mode_600_and_undo(self):
        f = FakeForge({"V/e": dict(OLD)}, keys={"v/e"})
        self.use(f)
        fml.lock_main("V/e", "adm", "sh")
        fml.lock_main("V/e", "adm", "sh")  # second run must not overwrite the snapshot with []
        self.assertEqual(json.loads(self.state.read_text())["V/e"], ["sheijden", "admforgejo"])
        self.assertEqual(oct(os.stat(self.state).st_mode & 0o777), "0o600")
        self.assertEqual(fml.undo_main("V/e", "adm"), ["sheijden", "admforgejo"])
        self.assertEqual(f.rules["V/e"]["push_whitelist_usernames"], ["sheijden", "admforgejo"])

    def test_other_repos_untouched(self):
        f = FakeForge({"V/f": dict(OLD), "V/g": dict(OLD)}, keys={"v/f"})
        self.use(f)
        fml.lock_main("V/f", "adm", "sh")
        self.assertEqual(f.rules["V/g"], OLD)

    def test_no_token_value_in_log(self):
        import contextlib, io
        f = FakeForge({"V/h": dict(OLD)}, keys={"v/h"})
        self.use(f)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fml.log("LOCKED %s" % json.dumps(fml.lock_main("V/h", "SECRETTOKEN", "SECRETTOKEN2")))
        self.assertNotIn("SECRETTOKEN", buf.getvalue())


class Hook(unittest.TestCase):
    """create-deploy-key.py calls the lock after the key is active, and --no-lock skips it."""
    def load(self):
        spec = importlib.util.spec_from_file_location("cdk", FP / "create-deploy-key.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def run_main(self, argv, lock_rc=0):
        m = self.load()
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        kf = tmp / "k"
        reg = tmp / "reg.json"
        reg.write_text(json.dumps({"keys": [{"repo": "V/z", "status": "planned", "key_file": str(kf), "title": "t"}]}))
        m.REG = reg
        calls = []
        class FakeTemp:
            def __call__(s, *a, **k):
                return s
            def __enter__(s):
                return "tok"
            def __exit__(s, *a):
                return False
        fake_fat = mock.Mock()
        fake_fat.sql.side_effect = ["", "7|9|2"]
        fake_fat.temp_token = FakeTemp()
        fake_fat.pod_api.return_value = (201, json.dumps({"id": 7}))
        fake_fat.lit = lambda s: "'%s'" % s
        with mock.patch.object(m, "fat", fake_fat), \
             mock.patch.object(m.fml, "cmd_lock", side_effect=lambda r: calls.append(r) or lock_rc), \
             mock.patch.object(m.subprocess, "run", side_effect=lambda cmd, **k: (_ for _ in ()).throw(FileNotFoundError) if False else
                               mock.Mock(stdout="x SHA256:abc", returncode=0)):
            # ssh-keygen is mocked: the key file must exist for chmod/read, create it in the fake
            def fake_run(cmd, **k):
                if cmd[0] == "ssh-keygen" and "-l" not in cmd:
                    kf.write_text("priv")
                    pathlib.Path(str(kf) + ".pub").write_text("ssh-ed25519 AAAA t")
                return mock.Mock(stdout="256 SHA256:abc t", returncode=0)
            with mock.patch.object(m.subprocess, "run", side_effect=fake_run):
                rc = m.main(argv)
        return rc, calls

    def test_registration_locks_main(self):
        rc, calls = self.run_main(["chg-x", "V/z", "--execute"])
        self.assertEqual((rc, calls), (0, [["V/z"]]))

    def test_no_lock_flag_skips(self):
        rc, calls = self.run_main(["chg-x", "V/z", "--execute", "--no-lock"])
        self.assertEqual((rc, calls), (0, []))

    def test_dry_run_locks_nothing(self):
        rc, calls = self.run_main(["chg-x", "V/z"])
        self.assertEqual(calls, [])

    def test_failed_lock_fails_the_registration(self):
        rc, calls = self.run_main(["chg-x", "V/z", "--execute"], lock_rc=1)
        self.assertEqual(rc, 1)


class Cleanup(unittest.TestCase):
    """No scratch directory survives a test, pass or fail (tsk-2026-12-21-130)."""
    def test_scratch_removed(self):
        def boom(*a, **k):
            raise AssertionError("expected")
        for broken in (False, True):
            with tempfile.TemporaryDirectory() as own, mock.patch.object(tempfile, "tempdir", own):
                patches = [mock.patch.object(fml, "lock_main", boom)] if broken else []
                for p in patches:
                    p.start()
                try:
                    result = unittest.TestResult()
                    T("test_no_token_value_in_log").run(result)
                    Hook("test_registration_locks_main").run(result)
                finally:
                    for p in patches:
                        p.stop()
                self.assertEqual(bool(result.failures), broken)
                self.assertEqual(os.listdir(own), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
