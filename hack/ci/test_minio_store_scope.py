#!/usr/bin/env python3
"""Each MinIO key store reads one key set, and only namespaces that use it may use it (tsk-2026-12-22-138).

Offline, from git: the stores, Roles and RoleBindings in storage/minio/app/keystore.yaml against every
consumer (VOLSYNC_S3_STORE in a Flux Kustomization, or a literal storeRef in an ExternalSecret).
"""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
APPS = ROOT / "kubernetes/main/apps"
MINIO = APPS / "storage/minio/app"
PREFIX = "minio-keys"


def docs(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]


def stores():
    """store name -> (secret names its ServiceAccount may get, namespaces that may use it)."""
    keystore = docs(MINIO / "keystore.yaml")
    roles = {d["metadata"]["name"]: d for d in keystore if d["kind"] == "Role"}
    out = {}
    for store in (d for d in keystore if d["kind"] == "ClusterSecretStore"):
        account = store["spec"]["provider"]["kubernetes"]["auth"]["serviceAccount"]["name"]
        subject = {"kind": "ServiceAccount", "name": account, "namespace": "storage"}
        secrets = set()
        for binding in (d for d in keystore if d["kind"] == "RoleBinding"):
            if subject in binding["subjects"]:
                for rule in roles[binding["roleRef"]["name"]]["rules"]:
                    if rule["apiGroups"] == ["authorization.k8s.io"] and rule["resources"] == ["selfsubjectrulesreviews"]:
                        continue
                    # Anything else must be exactly "get named Secrets"; a wildcard or extra verb shows up as "*".
                    exact = rule["apiGroups"] == [""] and rule["resources"] == ["secrets"] and rule["verbs"] == ["get"]
                    secrets |= set(rule.get("resourceNames", ["*"]) if exact else ["*"])
        namespaces = set()
        for condition in store["spec"].get("conditions", []):
            for expr in condition["namespaceSelector"]["matchExpressions"]:
                allow = expr["key"] == "kubernetes.io/metadata.name" and expr["operator"] == "In"
                namespaces |= set(expr["values"]) if allow else {"*"}
        out[store["metadata"]["name"]] = (secrets, namespaces)
    return out


def refs(node):
    """(store, key set) for every entry of an ExternalSecret spec that reads from a key store."""
    default = node.get("secretStoreRef", {}).get("name", "")
    for entry in node.get("data", []) + node.get("dataFrom", []):
        store = entry.get("sourceRef", {}).get("storeRef", {}).get("name", default)
        if store.startswith(PREFIX):
            source = entry.get("remoteRef") or entry.get("extract") or {}
            yield store, source.get("key", "*")


def consumers():
    """(namespace, store, key set, file)."""
    out = []
    for path in sorted(APPS.rglob("*.yaml")):
        if path.name.endswith(".sops.yaml") or PREFIX not in path.read_text():
            continue
        where = str(path.relative_to(ROOT))
        for doc in docs(path):
            spec = doc.get("spec", {})
            env = spec.get("postBuild", {}).get("substitute", {}) if doc.get("kind") == "Kustomization" else {}
            if env.get("VOLSYNC_S3_STORE", "").startswith(PREFIX):
                out.append((spec["targetNamespace"], env["VOLSYNC_S3_STORE"], env["VOLSYNC_S3_ITEM"], where))
            if doc.get("kind") == "ExternalSecret":
                namespace = path.relative_to(APPS).parts[0]
                out.extend((namespace, store, key, where) for store, key in refs(spec))
    return out


class MinioStoreScope(unittest.TestCase):
    def test_consumers_are_found(self):
        files = {where for _, _, _, where in consumers()}
        self.assertIn("kubernetes/main/apps/home-automation/esphome/install.yaml", files)
        self.assertIn("kubernetes/main/apps/restore-proef/stage/externalsecret.yaml", files)
        self.assertGreaterEqual(len(files), 12)

    def test_each_store_reads_one_key_set(self):
        for name, (secrets, _) in stores().items():
            self.assertEqual(len(secrets), 1, f"{name} may read {sorted(secrets)}")
            self.assertNotIn("*", secrets, f"{name} has no resourceNames")

    def test_every_readable_set_is_delivered(self):
        delivered = docs(MINIO / "kustomization.yaml")[0]["resources"]
        # A set is a SOPS file, or a Secret an ExternalSecret in this folder writes from one.
        copied = {d["spec"]["target"]["name"] for r in delivered if not r.endswith(".sops.yaml")
                  for d in docs(MINIO / r) if d.get("kind") == "ExternalSecret"}
        for name, (secrets, _) in stores().items():
            for secret in secrets:
                self.assertTrue(f"{secret}.sops.yaml" in delivered or secret in copied, f"{name} may read {secret}")

    def test_database_cannot_read_mirror_or_mini_keys(self):
        known = stores()
        for name, (secrets, namespaces) in known.items():
            if "database" in namespaces:
                self.assertNotIn("minio-iam-keys-backup-infra", secrets, name)
        for doc in docs(MINIO / "keys-cnpg.yaml"):
            self.assertEqual({e["secretKey"] for e in doc["spec"]["data"]},
                             {"CNPG_PG16_ACCESS_KEY", "CNPG_PG16_SECRET_KEY"})

    def test_every_consumer_is_served(self):
        known = stores()
        for namespace, store, key, where in consumers():
            self.assertIn(store, known, where)
            self.assertIn(key, known[store][0], f"{where}: {store} may not read {key}")
            self.assertIn(namespace, known[store][1], f"{where}: {namespace} may not use {store}")

    def test_no_namespace_without_a_consumer(self):
        for name, (_, namespaces) in stores().items():
            used = {namespace for namespace, store, _, _ in consumers() if store == name}
            self.assertEqual(namespaces, used, name)


if __name__ == "__main__":
    unittest.main()
