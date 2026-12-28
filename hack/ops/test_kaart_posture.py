#!/usr/bin/env python3
"""Offline tests for the kaart posture checks: the Authelia rules and the forged-header probe (mocked).

Run by hand: python3 hack/ops/test_kaart_posture.py (needs PyYAML). No workflow runs this file yet.
"""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / "kubernetes/main/apps"
sys.path.insert(0, str(APPS / "observability/cluster-health/app/scripts"))
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name
import ops_security_scan as scan  # noqa: E402

DOMAIN = "example.test"
HOST = f"kaart.{DOMAIN}"
CONFIG = (APPS / "security/authelia/app/config/configuration.yaml").read_text().replace("${SECRET_DOMAIN}", DOMAIN)


class Rules(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load(CONFIG)
        self.rules = self.cfg["access_control"]["rules"]
        self.first, self.second = [i for i, r in enumerate(self.rules) if r.get("domain") == [HOST]]

    def check(self, text, severity, returncode=0):
        done = mock.Mock(returncode=returncode, stderr="Error from server (Forbidden)",
                         stdout=json.dumps({"data": {"configuration.yaml": text}}))
        check = dict(scan.scan_checks(ROOT))["kaart_authelia_rules"]
        with mock.patch.object(scan, "run", return_value=done), mock.patch.object(scan, "log") as log:
            finding, = check()
        self.assertEqual(finding["severity"], severity, finding)
        self.assertNotIn(DOMAIN, str(finding))
        self.assertNotIn(DOMAIN, str(log.call_args_list))
        if severity == "high":
            self.assertIn("kaart/kaart-authelia", finding["remediation"])

    def red(self):
        self.check(yaml.safe_dump(self.cfg, sort_keys=False), "high")

    def test_checkout(self):
        self.assertTrue(scan.kaart_rules_verdict(self.cfg)[0])
        self.check(CONFIG, "info")

    def test_bypass_first(self):
        self.rules.insert(0, {"domain": HOST, "policy": "bypass"})
        self.red()

    def test_extra_access_after_deny(self):
        for policy in ("bypass", "one_factor"):
            with self.subTest(policy=policy):
                self.rules.append({"domain": [HOST], "policy": policy, "subject": ["group:users"]})
                self.red()
                self.rules.pop()

    def test_wrong_order(self):
        a, b = self.first, self.second
        self.rules[a], self.rules[b] = self.rules[b], self.rules[a]
        self.red()

    def test_wildcard_first(self):
        self.rules.insert(0, {"domain": [f"*.{DOMAIN}"], "policy": "two_factor"})
        self.red()

    def test_wrong_subject(self):
        self.rules[self.first]["subject"] = ["group:admins"]
        self.red()

    def test_extra_condition(self):
        for i in (self.first, self.second):
            with self.subTest(index=i):
                self.rules[i]["networks"] = ["private"]
                self.red()
                del self.rules[i]["networks"]

    def test_missing_deny(self):
        del self.rules[self.second]
        self.red()

    def test_unreadable_config(self):
        self.check("", "high", returncode=1)
        self.check(f"access_control: {DOMAIN}", "high")



class Probe(unittest.TestCase):
    def probe(self, outcome):
        seen, response = {}, mock.MagicMock(status=outcome)
        response.__enter__.return_value = response

        def opened(req, timeout):
            seen.update(url=req.full_url, headers=dict(req.header_items()))
            if isinstance(outcome, Exception):
                raise outcome
            return response

        done = mock.Mock(returncode=0, stderr="",
                         stdout=json.dumps({"data": {"configuration.yaml": CONFIG}}))
        check = dict(scan.scan_checks(ROOT))["kaart_forged_header"]
        with mock.patch.object(scan, "run", return_value=done), mock.patch.object(scan, "log") as log, \
                mock.patch.object(scan.urllib.request, "build_opener",
                                  return_value=mock.Mock(open=opened)) as build:
            finding, = check()
        self.assertEqual(build.call_args.args, (scan._NoRedirect,))
        self.assertEqual(seen["url"], f"https://{HOST}/")
        self.assertEqual(seen["headers"]["Remote-user"], "argus-forged")
        self.assertIn("teamregie", seen["headers"]["Remote-groups"])
        self.assertNotIn("Cookie", seen["headers"])
        response.read.assert_not_called()
        self.assertEqual(finding["target"], "kaart")
        self.assertNotIn(DOMAIN, str(finding))
        self.assertNotIn(DOMAIN, str(log.call_args_list))
        return finding

    def test_200_is_critical(self):
        finding = self.probe(200)
        self.assertEqual(finding["severity"], "critical")
        self.assertIn("AUTH BYPASS", finding["title"])
        self.assertIn("kaart/kaart-authelia", finding["remediation"])

    def test_redirect_to_the_portal_is_green(self):
        err = urllib.error.HTTPError(f"https://{HOST}/", 302, "Found",
                                     {"Location": f"https://auth.{DOMAIN}/?rd=x"}, io.BytesIO(b""))
        self.assertEqual(self.probe(err)["severity"], "info")

    def test_no_answer_is_low(self):
        self.assertEqual(self.probe(OSError("unreachable"))["severity"], "low")


if __name__ == "__main__":
    unittest.main()
