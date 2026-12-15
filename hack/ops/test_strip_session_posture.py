#!/usr/bin/env python3
"""Offline tests for the session-strip standing check (chg-2026-12-15-011, Argus A2, inc-2026-12-15-038).

    python3 -I hack/ops/test_strip_session_posture.py [-v]      # needs PyYAML

Green on the policy file of this checkout with a Programmed status; red when it is missing, un-programmed, for an
old generation, targets another gateway or route config, strips other headers, the listener https is gone, or the
teamregie route lost its host.
"""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/observability/cluster-health/app"
sys.path.insert(0, str(APP / "scripts"))
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name
import ops_security_scan as scan  # noqa: E402

DOMAIN = "example.test"
POLICY_FILE = ROOT / "kubernetes/main/apps/network/envoy-gateway/gateway/strip-session-tenant-policy.yaml"


def policy():
    p = yaml.safe_load(POLICY_FILE.read_text().replace("${SECRET_DOMAIN}", DOMAIN))
    p["metadata"]["generation"] = 1
    p["status"] = {"ancestors": [{"conditions": [
        {"type": "Accepted", "status": "True", "reason": "Accepted", "observedGeneration": 1},
        {"type": "Programmed", "status": "True", "reason": "Programmed", "observedGeneration": 1}]}]}
    return p


GW = {"spec": {"listeners": [{"name": "http"}, {"name": "https"}]}}
RT = {"spec": {"hostnames": [f"mypka-teamregie.{DOMAIN}"]}}


class T(unittest.TestCase):
    def sev(self, p=None, gw=GW, rt=RT):
        return scan.strip_policy_verdict(policy() if p is None else p, gw, rt)[0]

    def test_green_on_checkout(self):
        self.assertEqual(self.sev(), "info")

    def test_missing(self):
        self.assertEqual(scan.strip_policy_verdict(None, GW, RT)[0], "high")

    def test_not_programmed(self):
        p = policy(); p["status"]["ancestors"][0]["conditions"][1]["status"] = "False"
        self.assertEqual(self.sev(p), "high")

    def test_no_status(self):
        p = policy(); p["status"] = {}
        self.assertEqual(self.sev(p), "high")

    def test_old_generation(self):
        p = policy(); p["metadata"]["generation"] = 2
        self.assertEqual(self.sev(p), "medium")

    def test_other_gateway(self):
        p = policy(); p["spec"]["targetRef"]["name"] = "envoy-external"
        self.assertEqual(self.sev(p), "high")

    def test_renamed_route_config(self):
        p = policy(); p["spec"]["jsonPatches"][0]["name"] = "network/envoy-internal/https-v2"
        self.assertEqual(self.sev(p), "high")

    def test_strips_only_cookie(self):
        p = policy(); p["spec"]["jsonPatches"][0]["operation"]["value"] = ["cookie"]
        self.assertEqual(self.sev(p), "high")

    def test_other_host(self):
        p = policy(); op = p["spec"]["jsonPatches"][0]["operation"]
        op["jsonPath"] = op["jsonPath"].replace("mypka-teamregie.", "mypka-other.")
        self.assertEqual(self.sev(p), "high")

    def test_listener_gone(self):
        self.assertEqual(self.sev(gw={"spec": {"listeners": [{"name": "web"}]}}), "high")

    def test_route_lost_host(self):
        self.assertEqual(self.sev(rt={"spec": {"hostnames": [f"x.{DOMAIN}"]}}), "medium")

    def test_registered(self):
        self.assertIn("strip_session_policy", [n for n, _ in scan.scan_checks(Path("."))])


if __name__ == "__main__":
    unittest.main()
