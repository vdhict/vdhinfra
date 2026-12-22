#!/usr/bin/env python3
"""Manifest guard for the twin's PQC hop (tsk-2026-12-20-111): the proxy adds no reach into or out of the twin.

Text checks, stdlib only. Run: python3 -B hack/ha-twin/test_pqc_hop_manifests.py
"""
import pathlib
import re
import unittest

APP = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps/ha-twin"


def read(rel):
    return (APP / rel).read_text()


def code(rel):
    return "\n".join(x for x in read(rel).splitlines() if not x.lstrip().startswith("#"))


class PqcHop(unittest.TestCase):
    def test_listed(self):
        self.assertIn("./pqc-proxy/install.yaml", read("kustomization.yaml"))
        self.assertIn("./ha-twin-pqc-proxy.yaml", read("network-policies/app/kustomization.yaml"))

    def test_policy_is_narrow(self):
        c = code("network-policies/app/ha-twin-pqc-proxy.yaml")
        self.assertIn("app.kubernetes.io/name: ha-twin-pqc-proxy", c)
        for word in ("toEntities", "toCIDR", "toFQDNs", "fromCIDR", "cluster", "namespace: home-automation"):
            self.assertNotIn(word, c.replace("svc.cluster.local", ""))
        self.assertEqual(re.findall(r"fromEntities:\s*\n\s*- (\S+)", c), ["host"])
        self.assertNotIn("fromEndpoints", c)
        self.assertEqual(sorted(set(re.findall(r'port: "(\d+)"', c))), ["53", "8080", "8123"])

    def test_upstream_is_the_twin_only(self):
        c = code("pqc-proxy/app/helmrelease.yaml")
        self.assertEqual(re.findall(r"proxy_pass\s+(\S+);", c), ["http://ha-twin:8123"])
        self.assertNotIn("hostNetwork: true", c)
        self.assertNotIn("route:", c)

    def test_configmap_name_for_chart_5(self):
        # chart 5.x: a single chart-made ConfigMap carries the release name, without a suffix
        c = code("pqc-proxy/app/helmrelease.yaml")
        self.assertRegex(c, r"type: configMap\s*\n\s*name: ha-twin-pqc-proxy\n")


if __name__ == "__main__":
    unittest.main()
