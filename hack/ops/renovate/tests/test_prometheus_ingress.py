#!/usr/bin/env python3
"""Every rule of the Prometheus ingress list carries exactly the intended labels (tsk-2026-11-20-933). A block
inserted in the middle of a rule moved a serviceaccount label to another client; yamllint and kubeconform accept that.
A change to the list means a change to EXPECTED. Needs PyYAML."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
POLICY = ROOT / "kubernetes/main/apps/observability/kube-prometheus-stack/app/networkpolicy.yaml"
NS, APP, SA = "k8s:io.kubernetes.pod.namespace", "app.kubernetes.io/name", "k8s:io.cilium.k8s.policy.serviceaccount"
# (namespace, app label, service account); None = the label is not part of the rule
EXPECTED = [
    ("observability", "grafana", "grafana"),
    ("observability", None, "cluster-health"),
    ("observability", "aiops-morning-summary", "aiops"),
    ("observability", "teamregie-flows-writer", "teamregie-flows-writer"),
    ("observability", "z2m-watchdog", "z2m-watchdog"),
    ("renovate", "renovate-postmerge-check", "renovate-postmerge-check"),
]


class PrometheusIngress(unittest.TestCase):
    def test_each_client_rule_has_exactly_the_intended_labels(self):
        doc = next(d for d in yaml.safe_load_all(POLICY.read_text()) if d["metadata"]["name"] == "prometheus-ingress")
        rule = next(r for r in doc["spec"]["ingress"]
                    if any(e.get("matchLabels", {}).get(APP) == "grafana" for e in r.get("fromEndpoints", [])))
        got = [e["matchLabels"] for e in rule["fromEndpoints"]]
        want = [{k: v for k, v in zip((NS, APP, SA), row) if v} for row in EXPECTED]
        self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main()
