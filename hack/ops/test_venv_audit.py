#!/usr/bin/python3 -I
# Tests for venv-audit.py. Fakes only: no network, no uvx, no real alert.
import importlib.util
import json
import os
import stat
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="va-test-")
os.environ["PKA_VENV_AUDIT_HOME"] = TMP
os.environ["PKA_VENV_AUDIT_STATE"] = os.path.join(TMP, "state")
os.environ["PKA_ALERT_BIN"] = os.path.join(TMP, "fake-alert")
spec = importlib.util.spec_from_file_location("va", os.path.join(HERE, "venv-audit.py"))
va = importlib.util.module_from_spec(spec)
spec.loader.exec_module(va)


def mkvenv(rel, py="3.14.7"):
    d = os.path.join(TMP, rel)
    os.makedirs(os.path.join(d, "lib", "python3.14", "site-packages"), exist_ok=True)
    open(os.path.join(d, "pyvenv.cfg"), "w").write("home = /x\nversion = %s\n" % py)
    return d


def fake_alert():
    p = os.environ["PKA_ALERT_BIN"]
    open(p, "w").write('#!/bin/sh\necho "$@" >> "%s/alert.log"\n' % TMP)
    os.chmod(p, 0o755)
    open(os.path.join(TMP, "alert.log"), "w").close()


def alerts():
    return [l.strip() for l in open(os.path.join(TMP, "alert.log"))]


DEP_OK = {"dependencies": [{"name": "idna", "version": "3.20", "vulns": []}]}
DEP_BAD = {"dependencies": [{"name": "lxml", "version": "5.0", "vulns": [
    {"id": "PYSEC-1", "fix_versions": ["6.0"]}, {"id": "GHSA-nofix", "fix_versions": []}]}]}


class T(unittest.TestCase):
    def setUp(self):
        import shutil
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        fake_alert()
        mkvenv("pka-a/.venv")
        mkvenv("pka-b/.venvs/py3.14.7-2026-11-19")
        mkvenv("Code/pka-wires/w/.venv")
        mkvenv("pka-retired/2026-10-14/pka-x/.venv")      # retired: not live
        mkvenv("Code/pka-wires/_wt/z/.venv")              # worktree: not live
        mkvenv("Code/pka-wires/w/build/ci-venv")          # build venv: not live

    def test_discover_only_live_venvs(self):
        got = [v.replace(TMP + "/", "") for v in va.discover(TMP)]
        self.assertEqual(got, ["Code/pka-wires/w/.venv", "pka-a/.venv", "pka-b/.venvs/py3.14.7-2026-11-19"])

    def test_clean_run_stamps_ok_and_is_quiet(self):
        self.assertEqual(va.main([], lambda sp: DEP_OK), 0)
        self.assertEqual(alerts(), ["--ok venv-audit"])
        rep = json.load(open(os.path.join(va.STATE, "report.json")))
        self.assertEqual((rep["venvs"], rep["audited"], rep["fix_findings"]), (3, 3, 0))

    def test_fix_finding_alerts_once_and_no_fix_is_silent(self):
        self.assertEqual(va.main([], lambda sp: DEP_BAD), 0)
        a = alerts()
        self.assertEqual(len(a), 2)                      # one alert + the ok stamp
        self.assertIn("3 kwetsbare pakketten met fix", a[0])
        self.assertIn("PYSEC-1", a[0])
        self.assertNotIn("GHSA-nofix", a[0])
        rep = json.load(open(os.path.join(va.STATE, "report.json")))
        self.assertEqual(rep["no_fix_findings"], 3)
        va.main([], lambda sp: DEP_BAD)                  # same set again: no second alert within 6 days
        self.assertEqual(sum("kwetsbare" in x for x in alerts()), 1)

    def test_tool_error_means_no_stamp_and_an_alert(self):
        def boom(sp):
            raise RuntimeError("pip-audit rc 2: network")
        self.assertEqual(va.main([], boom), 1)
        a = alerts()
        self.assertTrue(any("niet gecontroleerd" in x for x in a))
        self.assertNotIn("--ok venv-audit", a)

    def test_dry_run_writes_nothing(self):
        self.assertEqual(va.main(["--dry-run"], lambda sp: DEP_BAD), 0)
        self.assertFalse(os.path.exists(va.STATE))
        self.assertEqual(alerts(), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
