#!/usr/bin/env python3
"""Offline tests for the gezin Authelia posture check (tsk-2026-10-23-010, Argus C1)."""
import json
import os
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/observability/cluster-health/app"
sys.path.insert(0, str(APP / "scripts"))
_DATA = tempfile.TemporaryDirectory()          # lib.py makes its dirs under DATA_DIR at import time
os.environ["DATA_DIR"] = _DATA.name
import ops_security_scan as scan  # noqa: E402

DOMAIN = "example.test"
HOST = f"gezin.{DOMAIN}"
CONFIG = ROOT / "kubernetes/main/apps/security/authelia/app/config/configuration.yaml"


def real_config() -> dict:
    return yaml.safe_load(CONFIG.read_text().replace("${SECRET_DOMAIN}", DOMAIN))


def rules(cfg):
    return cfg["access_control"]["rules"]


def idx(cfg, policy):
    return next(i for i, r in enumerate(rules(cfg)) if HOST in (r.get("domain") or []) and r["policy"] == policy)


class Rules(unittest.TestCase):
    def assert_red(self, cfg):
        ok, why = scan.gezin_rules_verdict(cfg)
        self.assertFalse(ok, why)
        self.assertNotIn(DOMAIN, why)

    def test_green_on_the_repo_config(self):
        ok, why = scan.gezin_rules_verdict(real_config())
        self.assertTrue(ok, why)
        self.assertNotIn(DOMAIN, why)

    def test_subject_order_does_not_matter(self):
        cfg = real_config()
        rules(cfg)[idx(cfg, "one_factor")]["subject"].reverse()
        self.assertTrue(scan.gezin_rules_verdict(cfg)[0])

    def test_red_when_the_wildcard_comes_first(self):
        cfg = real_config()
        r = rules(cfg)
        wild = next(i for i, x in enumerate(r) if f"*.{DOMAIN}" in (x.get("domain") or []))
        r.insert(0, r.pop(wild))
        self.assert_red(cfg)

    def test_red_on_bypass(self):
        cfg = real_config()
        rules(cfg).insert(0, {"domain": [HOST], "policy": "bypass"})
        self.assert_red(cfg)

    def test_red_on_regex_bypass_after_deny(self):
        cfg = real_config()
        rules(cfg).append({"domain_regex": [r"^gezin[.]example[.]test$"], "policy": "bypass"})
        self.assert_red(cfg)

    def test_red_without_gezin_group(self):
        cfg = real_config()
        rules(cfg)[idx(cfg, "one_factor")]["subject"].remove("group:gezin")
        self.assert_red(cfg)

    def test_red_without_networks(self):
        cfg = real_config()
        del rules(cfg)[idx(cfg, "one_factor")]["networks"]
        self.assert_red(cfg)

    def test_red_on_extra_conditions(self):
        for policy in ("one_factor", "deny"):
            with self.subTest(policy=policy):
                cfg = real_config()
                rules(cfg)[idx(cfg, policy)]["resources"] = ["^/x$"]
                self.assert_red(cfg)

    def test_red_without_the_deny(self):
        cfg = real_config()
        del rules(cfg)[idx(cfg, "deny")]
        self.assert_red(cfg)

    def test_red_on_extra_explicit_rule(self):
        cfg = real_config()
        rules(cfg).append({"domain": [HOST], "policy": "deny"})
        self.assert_red(cfg)

    def test_red_without_rules(self):
        cfg = real_config()
        del cfg["access_control"]["rules"]
        self.assert_red(cfg)

    def test_check_reads_the_live_configmap(self):
        cm = {"data": {"configuration.yaml": CONFIG.read_text().replace("${SECRET_DOMAIN}", DOMAIN)}}
        done = mock.Mock(returncode=0, stdout=json.dumps(cm), stderr="")
        with mock.patch.object(scan, "run", return_value=done) as run:
            (f,) = scan.check_gezin_authelia_rules()
        self.assertEqual(run.call_args[0][0][:6], ["kubectl", "-n", "security", "get", "configmap", "authelia-configmap"])
        self.assertEqual(f["severity"], "info")
        bad = real_config()
        rules(bad).insert(0, {"domain": [HOST], "policy": "bypass"})
        done.stdout = json.dumps({"data": {"configuration.yaml": yaml.safe_dump(bad)}})
        with mock.patch.object(scan, "run", return_value=done):
            (f,) = scan.check_gezin_authelia_rules()
        self.assertEqual(f["severity"], "high")


if __name__ == "__main__":
    unittest.main()
