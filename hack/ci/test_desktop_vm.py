#!/usr/bin/env python3
"""Guards for KubeVirt and the desktop VM (tsk-2026-12-27-518): every image the
operator starts is pinned by digest, the vendored manifest matches the release
line, the VM stays away from Home Assistant and its backup stays in the house."""
import hashlib
import pathlib
import re
import unittest

import yaml

APPS = pathlib.Path(__file__).resolve().parents[2] / "kubernetes/main/apps"
OP = APPS / "kubevirt/kubevirt/operator"
KUSTOMIZATION = (OP / "kustomization.yaml").read_text()
MANIFEST = (OP / "kubevirt-operator.yaml").read_bytes()
VM = (APPS / "desktop-vm/app/vm.yaml").read_text()
NAMES = """OPERATOR API CONTROLLER HANDLER LAUNCHER EXPORTPROXY EXPORTSERVER
SYNCHRONIZATIONCONTROLLER TEMPLATE_APISERVER TEMPLATE_CONTROLLER""".split()
REQUIRED = {f"VIRT_{n}_IMAGE" for n in NAMES} | {"GS_IMAGE", "PR_HELPER_IMAGE", "SIDECAR_SHIM_IMAGE"}
PINS = dict(re.findall(r"- name: (\w+_IMAGE)\n\s+value: (\S+)", KUSTOMIZATION))
RELEASE = re.search(r"^# release: (\S+)$", KUSTOMIZATION, re.M).group(1)


class DesktopVm(unittest.TestCase):
    def test_every_operator_image_is_digest_pinned(self):
        self.assertEqual(set(PINS), REQUIRED)
        for name, value in PINS.items():
            self.assertRegex(value, r"^quay\.io/kubevirt/[a-z-]+@sha256:[0-9a-f]{64}$", name)

    def test_operator_container_and_env_agree(self):
        digest = re.search(r"virt-operator\n\s+digest: (sha256:[0-9a-f]{64})", KUSTOMIZATION).group(1)
        self.assertTrue(PINS["VIRT_OPERATOR_IMAGE"].endswith(digest))

    def test_vendored_manifest_matches_release_line(self):
        self.assertIn(hashlib.sha256(MANIFEST).hexdigest(), KUSTOMIZATION)
        self.assertIn(f"name: KUBEVIRT_VERSION\n          value: {RELEASE}\n".encode(), MANIFEST)
        self.assertIn(f"virtio-container-disk:{RELEASE}@sha256:", VM)

    def test_vm_does_not_start_by_itself_before_install(self):
        self.assertRegex(VM, r"runStrategy: (Manual|Always)\n")

    def test_vm_stays_away_from_home_assistant(self):
        self.assertIn("podAntiAffinity:\n          requiredDuringScheduling", VM)
        self.assertIn("app.kubernetes.io/name: home-assistant", VM)

    def test_backup_uses_dedicated_minio_keys(self):
        install = (APPS / "desktop-vm/install.yaml").read_text()
        backup = next(
            doc for doc in yaml.safe_load_all(install)
            if doc["kind"] == "Kustomization" and doc["metadata"]["name"] == "desktop-vm-backup"
        )
        env = backup["spec"]["postBuild"]["substitute"]
        self.assertEqual(env["VOLSYNC_S3_STORE"], "minio-keys-desktop")
        self.assertEqual(env["VOLSYNC_S3_ITEM"], "minio-iam-keys-volsync-desktop")

        keystore = (APPS / "storage/minio/app/keystore.yaml").read_text()
        shared = next(
            doc for doc in yaml.safe_load_all(keystore)
            if doc["kind"] == "ClusterSecretStore" and doc["metadata"]["name"] == "minio-keys"
        )
        for condition in shared["spec"]["conditions"]:
            for expression in condition["namespaceSelector"]["matchExpressions"]:
                self.assertNotIn("desktop-vm", expression["values"])

    def test_backup_stays_in_the_house(self):
        cron = (APPS / "storage/minio-offsite-mirror/app/cronjob.yaml").read_text()
        self.assertIn('--exclude "/desktop-vm/**"', cron)


if __name__ == "__main__":
    unittest.main()
