"""Offline only. Run with python3 -B hack/forge-sse/test/test_sse_silo_canary.py."""
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
PARENT = ROOT / "kubernetes/main/apps/minio-canary"
APP = PARENT / "sse-silo/app"
spec = importlib.util.spec_from_file_location("check", APP / "check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class ManifestTest(unittest.TestCase):
    def test_app(self):
        def build(path):
            return list(yaml.safe_load_all(subprocess.check_output(["kustomize", "build", str(path)])))

        flux, = [d for d in build(PARENT) if d["metadata"]["name"] == "minio-canary-sse-silo"]
        self.assertEqual(ROOT / flux["spec"]["path"], APP)
        self.assertTrue(flux["spec"]["prune"])
        docs = build(APP)
        self.assertCountEqual([d["kind"] for d in docs], ["Job", "CiliumNetworkPolicy", "ConfigMap"])
        resources = {d["kind"]: d for d in docs}
        job = resources["Job"]["spec"]
        self.assertEqual(job["backoffLimit"], 0)
        self.assertEqual(job["activeDeadlineSeconds"], 600)
        self.assertNotIn("ttlSecondsAfterFinished", job)
        policy = resources["CiliumNetworkPolicy"]["spec"]
        self.assertEqual(policy["endpointSelector"]["matchLabels"], job["template"]["metadata"]["labels"])
        for direction in ("ingress", "egress"):
            self.assertEqual(policy[direction], [{}])
        pod = job["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        volumes = {v["name"]: v for v in pod["volumes"]}
        self.assertEqual(volumes["keys"]["emptyDir"]["medium"], "Memory")
        seed, kms, control = pod["initContainers"]
        client, = pod["containers"]
        cluster_docs = yaml.safe_load_all((PARENT.parent / "devtools/forge-pg/app/cluster.yaml").read_text())
        pg, = [d for d in cluster_docs if d and d["kind"] == "Cluster"]
        self.assertEqual(seed["image"], client["image"])
        self.assertEqual(client["image"], pg["spec"]["imageName"])
        reference = yaml.safe_load((PARENT / "bucket-settings/app/job.yaml").read_text())
        init = reference["spec"]["template"]["spec"]["initContainers"]
        silo_image, = [c["image"] for c in init if c["name"] == "silo"]
        for server in (kms, control):
            self.assertEqual(server["restartPolicy"], "Always")
            self.assertEqual(server["image"], silo_image)
            self.assertIn("pgsty/silo:", server["image"])
        self.assertIn("MINIO_KMS_SECRET_KEY_FILE", str(kms["env"]))
        self.assertNotIn("MINIO_KMS_SECRET_KEY_FILE", str(control))
        for container in (control, client):
            mount, = [m for m in container["volumeMounts"] if m["name"] == "keys"]
            self.assertEqual(mount["subPath"], "root")
            self.assertTrue(mount["readOnly"])
        self.assertEqual(resources["ConfigMap"]["data"]["check.py"], (APP / "check.py").read_text())


class S3Error(Exception):
    def __init__(self, code):
        super().__init__("sensitive diagnostic")
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self, disk, fault, control=False):
        self.disk = disk
        self.fault = fault
        self.control = control
        self.objects = {}

    def put_object(self, Bucket, Key, Body, ServerSideEncryption=None):
        if self.control:
            if ServerSideEncryption == "AES256" and self.fault != "accepted":
                raise S3Error("AccessDenied" if self.fault == "denied" else "KMSNotConfigured")
            return
        self.objects[Key] = (Body, ServerSideEncryption)
        directory = self.disk / Bucket / Key
        (directory / "uuid").mkdir(parents=True)
        sealed = ServerSideEncryption == "AES256"
        (directory / "xl.meta").write_bytes(b"Server-Side-Encryption" if sealed else b"plain")
        if self.fault == "missing" and Key == "sealed":
            return
        hidden = sealed or self.fault == "no-marker"
        if self.fault == "leak-" + Key:
            hidden = False
        (directory / "uuid/part.1").write_bytes(bytes(len(Body)) if hidden else Body)

    def get_object(self, Bucket, Key):
        body, header = self.objects[Key]
        if self.fault == "corrupt-" + Key:
            body = b"bad"
        return {"ServerSideEncryption": header, "Body": io.BytesIO(body)}


class CheckTest(unittest.TestCase):
    def exercise(self, fault):
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp)
            server = FakeS3(disk, fault)
            control = FakeS3(disk, fault, True)

            def barman(args, **kwargs):
                if fault == "archive":
                    raise RuntimeError("sensitive diagnostic")
                self.assertEqual(args[:-1], ["barman-cloud-wal-archive", "--endpoint-url",
                                            "http://127.0.0.1:9000", "-e", "AES256",
                                            "s3://sse-proof/barman", "canary"])
                wal = Path(args[-1])
                server.put_object(Bucket="sse-proof", Key=f"barman/canary/wals/{wal.name[:16]}/{wal.name}",
                                  Body=wal.read_bytes(), ServerSideEncryption="AES256")

            log = io.StringIO()
            with patch.object(check, "clients", return_value=(server, control, S3Error)) as clients, \
                    patch.object(check.subprocess, "run", side_effect=barman):
                if fault == "setup":
                    clients.side_effect = TimeoutError("sensitive diagnostic")
                status = check.run(log, disk, disk)
            return status, log.getvalue().splitlines()

    def test_success(self):
        self.assertEqual(self.exercise(None), (0, [
            "PASS setup", "PASS sse-roundtrip", "PASS plaintext-control", "PASS sse-disk",
            "PASS wal-archive", "PASS wal-disk", "PASS no-kms-refusal"]))

    def test_failures(self):
        for fault, step in {
            "setup": "setup",
            "corrupt-sealed": "sse-roundtrip",
            "no-marker": "plaintext-control",
            "leak-sealed": "sse-disk",
            "missing": "sse-disk",
            "archive": "wal-archive",
            "corrupt-" + check.WAL_KEY: "wal-archive",
            "leak-" + check.WAL_KEY: "wal-disk",
            "accepted": "no-kms-refusal",
            "denied": "no-kms-refusal",
        }.items():
            with self.subTest(fault=fault):
                status, lines = self.exercise(fault)
                self.assertNotEqual(status, 0)
                self.assertEqual(lines[-1], "FAIL " + step)
                for line in lines[:-1]:
                    self.assertRegex(line, "^PASS [a-z-]+$")


if __name__ == "__main__":
    unittest.main()
