"""Check the source manifests without requiring kubectl or a cluster."""

import json
import unittest
from pathlib import Path

import yaml


DIRECTORY = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/teamtest/schermtest-live"
NAME = "owui-schermtest"
LABEL = "app.kubernetes.io/name"


class SchermtestLiveJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        job = yaml.safe_load((DIRECTORY / "job.yaml").read_text())
        cls.job_name = job["metadata"]["name"]
        cls.deadline = job["spec"]["activeDeadlineSeconds"]
        cls.template = job["spec"]["template"]
        cls.pod = cls.template["spec"]
        cls.browser, = cls.pod["initContainers"]
        cls.app, = cls.pod["containers"]

    def test_job_name(self):
        self.assertEqual(self.job_name, "owui-schermtest-6")

    def test_app_command(self):
        tasks = json.loads((DIRECTORY / "schermtest-taken.json").read_text())["taken"]
        profiles = {task["id"]: task["soort"] for task in tasks}
        self.assertEqual(profiles["S2"], ["volwassen"])
        self.assertEqual(profiles["H1"], ["kind"])
        self.assertEqual(self.app["command"], [
            "python3", "-B", "/job/eval/schermtest_tijdelijk.py", "--taak", "S2,H1",
        ])

    def test_admin_secret_references(self):
        self.assertCountEqual(
            [entry for entry in self.app["env"] if entry["name"].startswith("WEBUI_ADMIN_")],
            [
                {"name": key, "valueFrom": {"secretKeyRef": {"name": "family-ai-openwebui", "key": key}}}
                for key in ("WEBUI_ADMIN_EMAIL", "WEBUI_ADMIN_PASSWORD")
            ],
        )

    def test_active_deadline(self):
        self.assertEqual(self.deadline, 10800)

    def test_temporary_storage(self):
        self.assertCountEqual(
            [(v["name"], v["emptyDir"]["sizeLimit"]) for v in self.pod["volumes"] if "emptyDir" in v],
            [("browser", "1Gi"), ("deel", "1Gi"), ("tmp", "256Mi"), ("prive", "16Mi")],
        )
        self.assertCountEqual(self.browser["volumeMounts"], [
            {"name": "browser", "mountPath": "/tmp"},
            {"name": "deel", "mountPath": "/deel"},
        ])
        self.assertCountEqual(self.app["volumeMounts"], [
            {"name": "script", "mountPath": "/job", "readOnly": True},
            {"name": "tmp", "mountPath": "/tmp"},
            {"name": "deel", "mountPath": "/deel"},
            {"name": "prive", "mountPath": "/prive"},
        ])
        env = {entry["name"]: entry.get("value") for entry in self.app["env"]}
        self.assertEqual(env["TMPDIR"], "/deel")
        self.assertEqual(env["SCHERMTEST_PRIVE"], "/prive")

    def test_config_map_files_and_mount(self):
        paths = [
            "eval/schermtest.py",
            "eval/schermtest_tijdelijk.py",
            "eval/schermtest-taken.json",
            "eval/testaccount.py",
            "content/kunnen.json",
            "content/startsuggesties.json",
        ]
        config = yaml.safe_load((DIRECTORY / "kustomization.yaml").read_text())
        generator, = config["configMapGenerator"]
        self.assertEqual(generator["name"], NAME)
        self.assertCountEqual([str(Path(f)) for f in generator["files"]], [Path(p).name for p in paths])
        for file in generator["files"]:
            self.assertTrue((DIRECTORY / file).is_file(), file)
        volume, = [v for v in self.pod["volumes"] if "configMap" in v]
        self.assertEqual(volume["configMap"]["name"], NAME)
        self.assertCountEqual(volume["configMap"]["items"], [
            {"key": Path(p).name, "path": p} for p in paths
        ])
        self.assertIn({"name": volume["name"], "mountPath": "/job", "readOnly": True},
                      self.app["volumeMounts"])

    def test_pinned_images_and_security(self):
        self.assertEqual(self.browser["restartPolicy"], "Always")
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertIs(self.pod["enableServiceLinks"], False)
        self.assertEqual(self.pod["securityContext"], {
            "runAsNonRoot": True,
            "runAsUser": 10000,
            "runAsGroup": 10000,
            "fsGroup": 10000,
            "seccompProfile": {"type": "RuntimeDefault"},
        })
        for container in (self.browser, self.app):
            with self.subTest(container=container["name"]):
                self.assertRegex(container["image"], r"@sha256:[0-9a-f]{64}$")
                self.assertEqual(container["securityContext"], {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                })

    def test_network_policies(self):
        policies = yaml.safe_load_all((DIRECTORY / "networkpolicy.yaml").read_text())
        specs = {p["metadata"]["name"]: p["spec"] for p in policies}
        job = {"matchLabels": {LABEL: NAME}}
        webui = {"matchLabels": {LABEL: "open-webui"}}
        http = [{"ports": [{"port": "8080", "protocol": "TCP"}]}]
        self.assertEqual(self.template["metadata"]["labels"][LABEL], NAME)
        self.assertEqual(specs[NAME]["endpointSelector"], job)
        self.assertCountEqual(specs[NAME]["egress"], [
            {"toEndpoints": [webui], "toPorts": http},
            {
                "toEndpoints": [{"matchLabels": {
                    "k8s:io.kubernetes.pod.namespace": "kube-system",
                    "k8s-app": "kube-dns",
                }}],
                "toPorts": [{
                    "ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")],
                    "rules": {"dns": [{"matchPattern": "*.family-ai.svc.cluster.local"}]},
                }],
            },
        ])
        self.assertEqual(specs[NAME + "-ingress"], {
            "endpointSelector": webui,
            "ingress": [{"fromEndpoints": [job], "toPorts": http}],
        })


if __name__ == "__main__":
    unittest.main()
