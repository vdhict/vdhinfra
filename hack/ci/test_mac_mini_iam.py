"""Offline checks for the one-shot mac-mini MinIO IAM Job."""
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
IAM = ROOT / "hack/minio-iam"
GEN = IAM / "sets/gen.py"
MINI = IAM / "sets/mac-mini"
APP = ROOT / "kubernetes/main/apps/storage/minio-iam-rest/app"


class MacMiniIAM(unittest.TestCase):
    def setUp(self):
        self.gen = runpy.run_path(str(GEN))
        self.job = yaml.safe_load((MINI / "job.yaml").read_text())["spec"]
        pod = self.job["template"]["spec"]
        self.env = {}
        for container in pod["initContainers"] + pod["containers"]:
            self.assertNotIn("envFrom", container)
            self.env[container["name"]] = {e["name"]: e for e in container["env"]}

    def test_identity_and_foreign_buckets(self):
        self.assertEqual(self.gen["SETS"]["mac-mini"], ["mac-mini-backup"])
        self.assertIn("mac-mini", self.gen["GITOPS_SETS"])
        self.assertNotIn("ttlSecondsAfterFinished", self.job)
        self.assertEqual(self.env["iam-apply"]["IDENTITIES"]["value"],
                         "mac-mini-backups-rw:mac-mini-backups:MAC_MINI:mac-mini-backup")
        prefix, mode, own, foreign = self.env["verify"]["IDS"]["value"].split("|")
        self.assertEqual((prefix, mode, own), ("MAC_MINI", "rw", "mac-mini-backups"))
        self.assertCountEqual(foreign.split(","), set(self.gen["ALL_BUCKETS"]) - {own})

    def test_root_only_in_apply(self):
        scoped = {"MAC_MINI_ACCESS_KEY", "MAC_MINI_SECRET_KEY"}
        root = {"MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"}
        for name, env in self.env.items():
            refs = {key: entry["valueFrom"]["secretKeyRef"]
                    for key, entry in env.items() if "valueFrom" in entry}
            self.assertEqual(set(refs), scoped | root if name == "iam-apply" else scoped)
            for key, ref in refs.items():
                secret = "minio-secret" if key in root else "minio-iam-keys-backup-infra"
                self.assertEqual(ref, {"name": secret, "key": key})

    def test_flux_and_network_policy(self):
        resources = yaml.safe_load((APP / "kustomization.yaml").read_text())["resources"]
        self.assertIn(MINI, [(APP / path).resolve() for path in resources])
        policy = yaml.safe_load((APP / "networkpolicy.yaml").read_text())
        key = "app.kubernetes.io/name"
        label = self.job["template"]["metadata"]["labels"][key]
        expressions = policy["spec"]["endpointSelector"]["matchExpressions"]
        self.assertTrue(any(expr["key"] == key and expr["operator"] == "In"
                            and label in expr["values"] for expr in expressions))

    def test_generator(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "policies").mkdir()
            (out / "sets").mkdir()
            script = shutil.copy(GEN, out / "sets")
            subprocess.run([sys.executable, "-I", script], check=True, stdout=subprocess.DEVNULL)
            for path in out.rglob("*"):
                if path.is_file() and path.suffix in {".yaml", ".json"}:
                    committed = IAM / path.relative_to(out)
                    self.assertTrue(path.read_bytes() == committed.read_bytes(), str(committed))


if __name__ == "__main__":
    unittest.main()
