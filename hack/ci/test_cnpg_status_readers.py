"""Offline: both readers of CNPG backup status must follow the ObjectStore for plugin clusters (tsk-2026-12-21-960)."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
NOW = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
OLD = "2026-01-01T00:00:00Z"
OK = [{"type": "ContinuousArchiving", "status": "True"}]
PLUGIN = [{"name": "barman-cloud.cloudnative-pg.io", "parameters": {"barmanObjectName": "store"}}]


def cluster(name, **spec):
    return {"metadata": {"namespace": "ns", "name": name}, "spec": spec,
            "status": {"conditions": OK, "firstRecoverabilityPoint": OLD, "lastSuccessfulBackup": OLD}}


def store(last, server="pg"):
    return {"items": [{"metadata": {"namespace": "ns", "name": "store"}, "status": {"serverRecoveryWindow": {
        server: {"firstRecoverabilityPoint": NOW, "lastSuccessfulBackupTime": last}}}}]}


class Readers(unittest.TestCase):
    def postcheck(self, stores, name="pg", plugins=PLUGIN):
        text = (ROOT / "hack/ops/chg-2026-11-28-109-postcheck.sh").read_text()
        code = text.split('STORES="$stores" py \'', 1)[1].split("\n')", 1)[0]
        return subprocess.run(["python3", "-I", "-c", code, NOW], input=json.dumps(
            {"items": [cluster(name, plugins=plugins)]}), env=dict(os.environ, STORES=json.dumps(stores)),
            text=True, capture_output=True, check=True).stdout

    def test_postcheck_judges_plugin_cluster_by_objectstore(self):
        self.assertIn("CNPG bad=0", self.postcheck(store(NOW)))
        self.assertIn("CNPG bad=1", self.postcheck(store(OLD)))
        self.assertIn("CNPG bad=1", self.postcheck({"items": []}))  # a plugin cluster is never skipped

    def test_explicit_server_overrides_cluster_name(self):
        plugin = [dict(PLUGIN[0], parameters=dict(PLUGIN[0]["parameters"], serverName="forge-pg-enc1"))]
        stores = store(NOW, "forge-pg-enc1")
        stores["items"][0]["status"]["serverRecoveryWindow"]["forge-pg"] = {
            "firstRecoverabilityPoint": OLD, "lastSuccessfulBackupTime": OLD}
        self.assertIn("CNPG bad=0", self.postcheck(stores, "forge-pg", plugin))
        self.assertEqual(self.collect(stores, "forge-pg", plugin)["forge-pg"], NOW)

    def test_collector_reports_the_objectstore_window(self):
        self.assertEqual(self.collect(store(NOW), "pg", PLUGIN), {"pg": NOW, "intree": OLD})

    def collect(self, stores, name, plugins):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "kubectl"
            clusters = json.dumps({"items": [cluster(name, plugins=plugins), cluster("intree", backup={})]})
            fake.write_text("#!/bin/sh\ncase \"$*\" in *objectstores*) echo '%s';; *) echo '%s';; esac\n"
                            % (json.dumps(stores), clusters))
            fake.chmod(0o755)
            out = subprocess.check_output(
                ["sh", str(ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts/collect_postgres.sh")],
                env=dict(os.environ, PATH=tmp + ":" + os.environ["PATH"]), text=True)
        return {c["name"]: c["first_recoverability_point"] for c in json.loads(out)["clusters"]}


if __name__ == "__main__":
    unittest.main()
