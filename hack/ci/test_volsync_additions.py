"""Offline checks for incremental IAM sets and the new VolSync repositories."""
import json
from pathlib import Path
import re
import runpy
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
IAM = ROOT / "hack/minio-iam"
APPS = ROOT / "kubernetes/main/apps"
# Import the pure planning helpers. No CLI, credential files, op or sops.
KEYS = runpy.run_path(str(IAM / "keysets.py"))
GEN = KEYS["GEN"]
TENANT = APPS / "mypka/boundary/tenant-backup"
CLOUD = APPS / "family-ai/cloud-backup/app"


class IncrementalKeys(unittest.TestCase):
    def test_only_missing_pairs(self):
        merge = KEYS["merge"]
        for name, additions in GEN["ADDITIONS"].items():
            old = {}
            for access in GEN["SETS"][name]:
                if access not in additions:
                    prefix = GEN["identities"]()[access]["pfx"]
                    old[prefix + "_ACCESS_KEY"] = access
                    old[prefix + "_SECRET_KEY"] = "x" * 40
            with patch.dict(merge.__globals__, random_key=lambda n: "y" * n):
                updated = merge(old, name)
            self.assertEqual(len(updated), len(old) + 2 * len(additions))
            self.assertTrue(old.items() <= updated.items())
            self.assertEqual(merge(updated, name), updated)
            for key in updated:
                partial = updated.copy()
                del partial[key]
                with self.assertRaises(SystemExit):
                    merge(partial, name)
            with self.assertRaises(SystemExit):
                merge({}, name)

    def test_tenant_retries_and_ambiguity(self):
        plan = KEYS["tenant_items"]
        items = [{"title": app + "-backup"} for app in GEN["MYPKA_APPS"]]
        self.assertEqual([app for app, _, create in plan(items[:-1], True) if create], ["print3d-work"])
        self.assertFalse(any(create for _, _, create in plan(items, True)))
        for entries, create in (([], True), (items[:-1], False), (items * 2, True), ([{}], True)):
            with self.assertRaises(SystemExit):
                plan(entries, create)

    def test_tenant_partial_retry_and_staging(self):
        # A previous attempt created just the first additional item.
        items = [{"title": "keukenbord-backup"}, {"title": "ortho-backup"}]
        created = []

        def fake_op(action, *args, data=None):
            if action == "list":
                return json.dumps(items)
            if action == "create":
                self.assertNotIn(data["title"], [i["title"] for i in items])
                created.append(data["title"])
                items.append({"title": data["title"]})
                return
            self.assertEqual(action, "get")
            name = args[0]
            self.assertIn(name, [i["title"] for i in items])
            return json.dumps({"title": name, "category": "API_CREDENTIAL", "fields": [
                {"label": "ACCESS_KEY", "type": "STRING", "value": "volsync-" + name[:-7]},
                {"label": "SECRET_KEY", "type": "CONCEALED", "value": "X" * 40},
                {"label": "RESTIC_PASSWORD", "type": "CONCEALED", "value": "Z" * 48}]})

        tenant = KEYS["tenant"]
        run = Mock()
        with patch.dict(tenant.__globals__, op=fake_op, run=run, random_key=lambda n: "Y" * n), patch("builtins.print"):
            tenant(True)
            tenant(True)
            self.assertEqual(len(created), 10)
            run.assert_not_called()
            tenant(False)
            run.assert_called_once()
            staged = run.call_args.args[1]["stringData"]
            self.assertEqual(set(staged), {
                "VS_" + GEN["pfx"](app) + "_" + suffix
                for app in GEN["MYPKA_APPS"] for suffix in ("ACCESS_KEY", "SECRET_KEY")})
            self.assertNotIn("Z" * 48, staged.values())

    def test_jobs_preserve_users(self):
        for name in ("volsync-family", "volsync-home", "volsync-mypka"):
            job = yaml.safe_load((IAM / "sets" / name / "job.yaml").read_text())
            init = job["spec"]["template"]["spec"]["initContainers"][0]
            self.assertIn({"name": "PRESERVE_USERS", "value": "true"}, init["env"])
            if name != "volsync-mypka":
                self.assertEqual(job["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/force"], "enabled")


class Repositories(unittest.TestCase):
    def test_offsite_boundary(self):
        allowed = ["cnpg-backups", "volsync"]
        cron = yaml.safe_load((APPS / "storage/minio-offsite-mirror/app/cronjob.yaml").read_text())
        container, = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]
        script, = container["args"]
        self.assertEqual(re.findall(r"for bucket in ([^;]+);", script), [" ".join(allowed)])
        self.assertNotIn("mypka-volsync", script)
        policy = json.loads((IAM / "policies/offsite-mirror-ro.json").read_text())
        self.assertEqual(policy, GEN["buckets_ro"](allowed))
        for name in ("mirror", "backup-infra"):
            pod = yaml.safe_load((IAM / "sets" / name / "job.yaml").read_text())["spec"]["template"]["spec"]
            init = pod["initContainers"][0]
            canary, = [e["value"] for e in init["env"] if e["name"] == "CANARY_BUCKETS"]
            self.assertEqual(canary.split(), allowed)
            ids, = [e["value"] for e in pod["containers"][0]["env"] if e["name"] == "IDS"]
            mirror, = [v for v in ids.split() if v.startswith("MIRROR_RO|")]
            _, mode, own, denied = mirror.split("|")
            self.assertEqual((mode, own.split(",")), ("ro", allowed))
            self.assertTrue({"mypka-volsync", "family-ai-volsync", "forge-volsync"} <= set(denied.split(",")))

    def test_tenant_iam(self):
        job = yaml.safe_load((IAM / "sets/volsync-mypka/job.yaml").read_text())
        apply, restic = job["spec"]["template"]["spec"]["initContainers"]
        identities, = [e["value"].split() for e in apply["env"] if e["name"] == "IDENTITIES"]
        repos, = [e["value"].split() for e in restic["env"] if e["name"] == "IDS"]
        self.assertEqual(len(identities), 12)
        for app in GEN["MYPKA_APPS"]:
            bucket = "volsync" if app == "keukenbord" else "mypka-volsync"
            prefix = "VS_" + GEN["pfx"](app)
            self.assertIn(f"volsync-{app}-rw:{bucket}:{prefix}:volsync-{app}", identities)
            self.assertIn(f"{prefix}|{bucket}/{app}", repos)
            policy = json.loads((IAM / "policies" / f"volsync-{app}-rw.json").read_text())
            self.assertEqual(policy, GEN["prefix_rw"](bucket, app))
            location, listing, objects = policy["Statement"]
            arn = "arn:aws:s3:::" + bucket
            self.assertEqual(location["Resource"], [arn])
            self.assertEqual(listing["Resource"], [arn])
            self.assertEqual(listing["Condition"]["StringLike"]["s3:prefix"], [app + "/*"])
            self.assertEqual(objects["Resource"], [f"{arn}/{app}/*"])
            self.assertFalse(any("s3:CreateBucket" in st["Action"] for st in policy["Statement"]))

    def test_tenant_paths(self):
        route = yaml.safe_load((APPS / "storage/minio/app/httproute-keukenbord.yaml").read_text())
        paths = [(m["path"]["type"], m["path"]["value"]) for rule in route["spec"]["rules"] for m in rule["matches"]]
        expected = [("PathPrefix", "/mypka-volsync/" + a) for a in GEN["MYPKA_APPS"] if a != "keukenbord"]
        expected.append(("PathPrefix", "/volsync/keukenbord"))
        for bucket in ("/volsync", "/mypka-volsync"):
            expected.extend([("Exact", bucket), ("Exact", bucket + "/")])
        self.assertCountEqual(paths, expected)
        policy = yaml.safe_load((TENANT / "networkpolicy.yaml").read_text())
        rule, = policy["spec"]["egress"]
        port, = rule["toPorts"]
        self.assertEqual(port["serverNames"], route["spec"]["hostnames"])
        self.assertEqual(port["ports"], [{"port": "10443", "protocol": "TCP"}])

    def test_sources(self):
        files = [APPS / "home-automation/home-assistant/app/homedir-backup.yaml",
                 APPS / "family-ai/gezinsdienst/app/volsync.yaml"]
        for folder in (TENANT, CLOUD):
            resources = yaml.safe_load((folder / "kustomization.yaml").read_text())["resources"]
            files.extend(folder / r for r in resources if r != "./networkpolicy.yaml")
        claims = set()
        minutes = set()
        for path in files:
            es, source, *_ = yaml.safe_load_all(path.read_text())
            app = source["metadata"]["name"]
            claim = source["spec"]["sourcePVC"]
            claims.add(claim)
            minute, *rest = source["spec"]["trigger"]["schedule"].split()
            self.assertEqual(rest, ["*"] * 4)
            self.assertIn(int(minute), range(60))
            minutes.add(minute)
            r = source["spec"]["restic"]
            self.assertEqual(r["repository"], es["spec"]["target"]["name"])
            self.assertEqual(r["copyMethod"], "Snapshot")
            self.assertEqual(r["cacheStorageClassName"], "openebs-hostpath")
            self.assertEqual(r["retain"], {"hourly": 24, "daily": 7})
            self.assertEqual(r["pruneIntervalDays"], 7)
            self.assertIn("requests", r["moverResources"])
            rwx = claim in ("family-cloud-digest-state", "hermes-cloud-spend-shared")
            self.assertEqual(r["accessModes"], ["ReadWriteMany" if rwx else "ReadWriteOnce"])
            self.assertEqual(r["storageClassName"], "rook-ceph-filesystem" if rwx else "rook-ceph-block")
            self.assertEqual(r["volumeSnapshotClassName"], "csi-ceph-filesystem" if rwx else "csi-ceph-blockpool")
            family = "family-ai" in path.parts
            access = ("family-ai-" if family else "volsync-") + app
            ident = GEN["identities"]()[access]
            policy = json.loads((IAM / "policies" / (ident["policy"] + ".json")).read_text())
            bucket = "mypka-volsync" if path.parent == TENANT else "family-ai-volsync" if family else "volsync"
            self.assertEqual(ident["own"], f"{bucket}/{app}")
            self.assertEqual(policy, GEN["prefix_rw"](bucket, app))
            repo = es["spec"]["target"]["template"]["data"]["RESTIC_REPOSITORY"]
            self.assertTrue(repo.endswith("/" + ident["own"]))
            if path.parent == TENANT:
                self.assertEqual(es["spec"]["secretStoreRef"]["name"], "onepassword-mypka")
                self.assertEqual(repo, "s3:https://s3-volsync.${SECRET_DOMAIN}/mypka-volsync/" + app)
                for ref in es["spec"]["data"]:
                    self.assertEqual(ref["remoteRef"], {"key": app + "-backup", "property": ref["secretKey"]})
                security = r["moverSecurityContext"]
                self.assertTrue(security["runAsNonRoot"])
                uid = {"teamregie": 10020, "mypka-runner": 10010}.get(app, 10001)
                for key in ("runAsUser", "runAsGroup", "fsGroup"):
                    self.assertEqual(security[key], uid, claim)
                self.assertEqual(security["seccompProfile"]["type"], "RuntimeDefault")
                self.assertEqual(r["moverPodLabels"]["vdhinfra.io/role"], "tenant-volsync-mover")
            else:
                for ref in es["spec"]["data"]:
                    if ref["secretKey"] != "RESTIC_PASSWORD":
                        self.assertEqual(ref["remoteRef"]["property"], ident["pfx"] + "_" + ref["secretKey"])
        # Retained orphan claims use the common component. No claim may enter the inventory.
        for folder in ("database/influxdb-influxdb2", "home-automation/node-red-config"):
            k = yaml.safe_load((APPS / folder / "app/kustomization.yaml").read_text())
            self.assertEqual(k["resources"], ["./networkpolicy.yaml"])
            self.assertEqual(k["components"], ["../../../../components/volsync"])
            variables = yaml.safe_load((APPS / folder / "install.yaml").read_text())["spec"]["postBuild"]["substitute"]
            claims.add(variables["VOLSYNC_CLAIM"])
            self.assertEqual(variables["APP"], variables["VOLSYNC_CLAIM"])
            identity = GEN["identities"]()["volsync-" + variables["APP"]]
            self.assertEqual(identity["own"], "volsync/" + variables["APP"])
            self.assertEqual(variables["VOLSYNC_S3_STORE"], "minio-keys-home")
            self.assertEqual(variables["VOLSYNC_S3_ITEM"], "minio-iam-keys-volsync-home")
            for suffix in ("AK", "SK"):
                prop = "ACCESS_KEY" if suffix == "AK" else "SECRET_KEY"
                self.assertEqual(variables[f"VOLSYNC_S3_{suffix}_FIELD"], "VS_" + GEN["pfx"](variables["APP"]) + "_" + prop)
            operations = yaml.safe_load(k["patches"][0]["patch"])
            schedule, = [op["value"] for op in operations if op["path"] == "/spec/trigger/schedule"]
            minutes.add(schedule.split()[0])
        self.assertEqual(len(minutes), 18)
        self.assertEqual(claims, {
            "home-assistant-homedir", "node-red-config", "influxdb-influxdb2", "gezinsdienst-data",
            "family-cloud-digest-state", "hermes-cloud-spend-shared", "hermes-profiel-cloud-spend-3",
            "ortho-data", "school-data", "tennis-data", "voetbal-data", "travel-vdh-data", "trip-autopilot-data",
            "flight-checkin-data", "weerbutler-data", "teamregie-state", "mypka-runner-data", "print3d-work",
        })


if __name__ == "__main__":
    unittest.main()
