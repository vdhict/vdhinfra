#!/usr/bin/env python3
"""Check audit webhook routing and optionally exercise the deployed Vector rules."""

import json
import os
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

import yaml

APPS = Path(__file__).resolve().parents[2] / "kubernetes/main/apps"
VECTOR_BIN = os.environ.get("VECTOR_BIN")


def values(app):
    return yaml.safe_load((APPS / app / "app/helmrelease.yaml").read_text())["spec"]["values"]


def endpoint(name):
    controller = values(f"storage/{name}")["controllers"][name]
    return urlsplit(controller["containers"]["app"]["env"]["MINIO_AUDIT_WEBHOOK_ENDPOINT_vector"])


class AuditLabel(unittest.TestCase):
    def setUp(self):
        config = values("observability/vector")["customConfig"]
        self.source = config["sources"]["minio_audit"]
        self.transform = config["transforms"]["minio_audit_normalize"]

    def test_manifests(self):
        minio = endpoint("minio")
        self.assertEqual(minio.query, "")
        self.assertEqual(endpoint("silo"), minio._replace(query="server=silo"))
        self.assertEqual(minio.path, self.source["path"])
        self.assertEqual(self.source["query_parameters"], ["server"])

    def test_silo_egress(self):
        app = APPS / "storage/silo/app"
        resources = yaml.safe_load((app / "kustomization.yaml").read_text())["resources"]
        self.assertIn("networkpolicy.yaml", resources)
        policy = yaml.safe_load((app / "networkpolicy.yaml").read_text())
        self.assertEqual(policy["kind"], "CiliumNetworkPolicy")
        self.assertEqual(policy["metadata"]["name"], "silo-egress")
        self.assertNotIn("specs", policy)
        spec = policy["spec"]
        self.assertEqual(set(spec), {"endpointSelector", "egress"})
        self.assertEqual(spec["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "silo"}})

        service = yaml.safe_load((APPS / "observability/vector/app/minio-audit-service.yaml").read_text())
        selector = service["spec"]["selector"]
        self.assertEqual(selector, {"app.kubernetes.io/name": "vector", "app.kubernetes.io/instance": "vector"})
        self.assertEqual(endpoint("silo").port, 8687)
        namespace = "k8s:io.kubernetes.pod.namespace"
        self.assertCountEqual(spec["egress"], [
            {
                "toEndpoints": [{"matchLabels": {namespace: "kube-system", "k8s-app": "kube-dns"}}],
                "toPorts": [{"ports": [{"port": "53", "protocol": "UDP"}, {"port": "53", "protocol": "TCP"}]}],
            },
            {
                "toEndpoints": [{"matchLabels": {namespace: "observability", **selector}}],
                "toPorts": [{"ports": [{"port": "8687", "protocol": "TCP"}]}],
            },
        ])

    @unittest.skipUnless(VECTOR_BIN, "Set VECTOR_BIN to run the local Vector audit POST test")
    def test_vector(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        address = f"127.0.0.1:{port}"
        self.source["address"] = address
        with tempfile.TemporaryDirectory() as directory:
            config = {
                "data_dir": directory,
                "sources": {"minio_audit": self.source},
                "transforms": {"minio_audit_normalize": self.transform},
                "sinks": {"out": {
                    "type": "console",
                    "inputs": ["minio_audit_normalize"],
                    "encoding": {"codec": "json"},
                }},
            }
            path = Path(directory) / "vector.yaml"
            path.write_text(yaml.safe_dump(config))
            with subprocess.Popen([VECTOR_BIN, "--config", str(path)], stdout=subprocess.PIPE) as proc:
                try:
                    deadline = time.monotonic() + 10
                    while True:
                        self.assertIsNone(proc.poll(), "Vector exited during startup")
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=1):
                                break
                        except OSError:
                            if time.monotonic() >= deadline:
                                self.fail("Vector did not start listening")
                            time.sleep(0.05)
                    self.check_posts(f"http://{address}{self.source['path']}", proc.stdout)
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()

    def check_posts(self, url, output):
        client = build_opener(ProxyHandler({}))
        body = json.dumps({
            "api": {"name": "GetObject", "bucket": "example", "object": "docs/item", "statusCode": 200},
            "accessKey": "volsync-test",
            "requestHeader": {"Authorization": "header-marker"},
        }).encode()
        for query, hostname in [("", "minio"), ("?server=silo", "silo"), ("?server=bogus", "minio")]:
            with client.open(url + query, data=body, timeout=5) as response:
                self.assertEqual(response.status, 200)
            self.assertTrue(select.select([output], [], [], 5)[0], f"No Vector output for {query!r}")
            event = json.loads(output.readline())
            self.assertEqual(event.pop("hostname"), hostname)
            self.assertEqual(event["job"], "minio-audit")
            self.assertEqual(event["source"], "minio-audit")
            self.assertEqual(event["app"], "volsync-test")
            message = json.loads(event["message"])
            self.assertEqual(set(message), {"api", "bucket", "prefix", "status", "remotehost", "ua", "ak"})
            self.assertEqual(message["api"], "GetObject")
            for marker in ("requestHeader", "header-marker", "server", "silo", "bogus"):
                self.assertNotIn(marker, json.dumps(event))


if __name__ == "__main__":
    unittest.main(verbosity=2)
