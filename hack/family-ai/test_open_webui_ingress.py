"""Only the two chat gateways may reach Open WebUI."""

import unittest
from pathlib import Path

import yaml


DIRECTORY = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/network-policies/app"


class OpenWebUIIngressTest(unittest.TestCase):
    def test_policies_listed(self):
        config = yaml.safe_load((DIRECTORY / "kustomization.yaml").read_text())
        resources = [Path(resource) for resource in config["resources"]]
        self.assertIn(Path("default-deny.yaml"), resources)
        self.assertIn(Path("open-webui.yaml"), resources)

    def test_gateway_only_ingress(self):
        policy = yaml.safe_load((DIRECTORY / "open-webui.yaml").read_text())
        self.assertEqual(policy["kind"], "CiliumNetworkPolicy")
        self.assertEqual(policy["metadata"]["name"], "open-webui")
        spec = policy["spec"]
        self.assertEqual(spec["endpointSelector"], {
            "matchLabels": {"app.kubernetes.io/name": "open-webui"},
        })
        self.assertCountEqual(spec["ingress"], [
            {
                "fromEndpoints": [{"matchLabels": {
                    "k8s:io.kubernetes.pod.namespace": "network",
                    "gateway.envoyproxy.io/owning-gateway-name": gateway,
                }}],
                "toPorts": [{"ports": [{"port": "8080", "protocol": "TCP"}]}],
            }
            for gateway in ("envoy-internal", "envoy-gezin")
        ])


if __name__ == "__main__":
    unittest.main()
