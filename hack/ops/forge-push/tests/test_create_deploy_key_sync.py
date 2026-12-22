#!/usr/bin/env python3
"""Tests for create-deploy-key.py calling pr-identity-sync (tsk-2026-12-22-102). No network, no forge.
Run: python3 -I hack/ops/forge-push/tests/test_create_deploy_key_sync.py
"""
import contextlib
import importlib.util
import io
import pathlib
import sys
import unittest
from unittest import mock

FP = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FP.parent / "lib"))
spec = importlib.util.spec_from_file_location("create_deploy_key", FP / "create-deploy-key.py")
cdk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cdk)


class T(unittest.TestCase):
    def test_sync_command_is_execute_with_chg_and_isolated(self):
        c = cdk.sync_cmd("chg-x")
        self.assertEqual(c[1], "-I")
        self.assertTrue(c[2].endswith("forge-identities.py"))
        self.assertEqual(c[3:], ["pr-identity-sync", "--execute", "--chg=chg-x"])

    def test_run_sync_returns_rc_and_reports_failure(self):
        with mock.patch.object(cdk.subprocess, "run", return_value=mock.Mock(returncode=0)):
            self.assertEqual(cdk.run_sync("c"), 0)
        buf = io.StringIO()
        with mock.patch.object(cdk.subprocess, "run", return_value=mock.Mock(returncode=3)), contextlib.redirect_stdout(buf):
            self.assertEqual(cdk.run_sync("c"), 3)
        self.assertIn("PR-IDENTITY-SYNC FAILED", buf.getvalue())

    def test_merge_lock_runs_first_and_a_failed_lock_stops_the_sync(self):
        c = cdk.lock_cmd("chg-x", "VDHICT/n")
        self.assertEqual(c[3:], ["merge-lock", "--execute", "--repos=VDHICT/n", "--chg=chg-x"])
        calls = []
        def fake(cmd, **kw):
            calls.append(cmd[3])
            return mock.Mock(returncode=0)
        with mock.patch.object(cdk.subprocess, "run", side_effect=fake):
            self.assertEqual(cdk.run_sync("c", "VDHICT/n"), 0)
        self.assertEqual(calls, ["merge-lock", "pr-identity-sync"])
        calls.clear()
        buf = io.StringIO()
        with mock.patch.object(cdk.subprocess, "run", side_effect=lambda cmd, **kw: (calls.append(cmd[3]), mock.Mock(returncode=2))[1]), contextlib.redirect_stdout(buf):
            self.assertEqual(cdk.run_sync("c", "VDHICT/n"), 2)
        self.assertEqual(calls, ["merge-lock"])
        self.assertIn("MERGE-LOCK FAILED", buf.getvalue())

    def test_dry_run_plans_the_sync_and_runs_nothing(self):
        reg = {"keys": [{"repo": "VDHICT/n", "status": "planned", "key_file": "/nonexistent/k", "title": "t"}]}
        buf = io.StringIO()
        with mock.patch.object(cdk.json, "load", return_value=reg), mock.patch("builtins.open", mock.mock_open(read_data="{}")), \
             mock.patch.object(cdk.fat, "sql", return_value=""), \
             mock.patch.object(cdk.subprocess, "run", side_effect=AssertionError("ran in dry run")), contextlib.redirect_stdout(buf):
            self.assertEqual(cdk.main(["chg-x", "VDHICT/n"]), 0)
        self.assertIn("pr-identity-sync --execute", buf.getvalue())
        self.assertIn("dry run", buf.getvalue())
        buf = io.StringIO()
        with mock.patch.object(cdk.json, "load", return_value=reg), mock.patch("builtins.open", mock.mock_open(read_data="{}")), \
             mock.patch.object(cdk.fat, "sql", return_value=""), contextlib.redirect_stdout(buf):
            cdk.main(["chg-x", "VDHICT/n", "--no-sync"])
        self.assertIn("pr-identity-sync SKIPPED", buf.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=1)
