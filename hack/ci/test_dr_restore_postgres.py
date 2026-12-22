"""Offline: 20-restore-postgres.sh creates the ObjectStore itself, the suspended KS does not (tsk-2026-12-21-960)."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/main/apps/database/postgres16/app"
FAKE = r"""#!/usr/bin/env bash
echo "${0##*/} $*" >> "$LOG"
case "$*" in
  *"get kustomization"*) echo true ;;
  *"rollout status"*) [[ -z ${NO_PLUGIN:-} ]] ;;
  *"get cluster postgres16 -o jsonpath"*) echo "Cluster in healthy state" ;;
  *"get cluster postgres16"*) exit 1 ;;
esac
"""


class Restore(unittest.TestCase):
    def run_script(self, **env):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls"
            log.write_text("")
            for tool in ("kubectl", "flux"):
                (Path(tmp) / tool).write_text(FAKE)
                (Path(tmp) / tool).chmod(0o755)
            res = subprocess.run(
                ["bash", str(ROOT / "hack/disaster-recovery/20-restore-postgres.sh"), "--pitr-backup-id", "20260101T000000"],
                env=dict(os.environ, PATH=tmp + ":" + os.environ["PATH"], LOG=str(log), FORCE="1", **env),
                text=True, capture_output=True, timeout=60)
            return res, log.read_text().splitlines()

    def test_objectstore_and_secrets_exist_before_the_cluster(self):
        res, calls = self.run_script()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        store = next(i for i, c in enumerate(calls) if "apply" in c and "objectstore.yaml" in c and "secrets.yaml" in c)
        cluster = next(i for i, c in enumerate(calls) if "apply -f" in c and "postgres16-recovery" in c)
        self.assertLess(store, cluster)

    def test_no_plugin_no_cluster(self):
        res, calls = self.run_script(NO_PLUGIN="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse([c for c in calls if " apply " in c])

    def test_template_and_objectstore_agree(self):
        template = (ROOT / "hack/disaster-recovery/recovery-templates/postgres16-recovery.yaml").read_text()
        self.assertIn("barmanObjectName: postgres16\n", template)
        self.assertIn("serverName: postgres16\n", template)
        self.assertIn("  name: postgres16\n", (APP / "objectstore.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
