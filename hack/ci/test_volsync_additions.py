"""Check the seven additional VolSync sources after Flux substitution."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCES = {
    "home-assistant-homedir": ("home", 0),
    "node-red-config": ("home", 1000),
    "influxdb-influxdb2": ("home", 1000),
    "gezinsdienst-data": ("family", 65534),
    "family-cloud-digest-state": ("family", 10000),
    "hermes-cloud-spend-shared": ("family", 10000),
    "hermes-profiel-cloud-spend-3": ("family", 10000),
}


@unittest.skipUnless(shutil.which("flux") and shutil.which("yq"), "requires flux and yq")
class VolsyncAdditions(unittest.TestCase):
    def test_sources(self):
        schedules = set()
        for name, (group, uid) in SOURCES.items():
            with self.subTest(name=name):
                output = subprocess.check_output(["bash", "-c", """
                    source hack/disaster-recovery/lib.sh
                    lookup_app "$1"
                    render_app
                    APP="$app" SECRET="$secret" yq -N -o=json -I=0 '
                      select((.kind == "ReplicationSource" and .metadata.name == strenv(APP)) or
                             (.kind == "ExternalSecret" and .spec.target.name == strenv(SECRET)))
                      | {(.kind): .spec}' <<< "$rendered"
                """, "test", name], cwd=ROOT, text=True)
                specs = {k: v for line in output.splitlines() for k, v in json.loads(line).items()}
                src, secret = specs["ReplicationSource"], specs["ExternalSecret"]
                self.assertEqual(src["sourcePVC"], name)
                schedules.add(src["trigger"]["schedule"])
                restic = src["restic"]
                self.assertEqual(restic["copyMethod"], "Snapshot")
                self.assertEqual(restic["retain"], {"hourly": 24, "daily": 7})
                ctx = restic["moverSecurityContext"]
                self.assertEqual((ctx["runAsUser"], ctx["runAsGroup"], ctx["fsGroup"]), (uid,) * 3)
                family = group == "family"
                bucket = "family-ai-volsync" if family else "volsync"
                self.assertEqual(secret["target"]["template"]["data"]["RESTIC_REPOSITORY"],
                                 f"s3:http://minio.storage.svc.cluster.local:9000/{bucket}/{name}")
                prefix = ("FA_" if family else "VS_") + name.upper().replace("-", "_")
                refs = {item["remoteRef"]["property"]: item["remoteRef"]["key"] for item in secret["data"]}
                password = "RESTIC_PASSWORD" if family else "VOLSYNC_REPO_PASSWORD"
                self.assertEqual(refs, {
                    password: "minio-family-ai-volsync" if family else "minio",
                    prefix + "_ACCESS_KEY": "minio-iam-keys-volsync-" + group,
                    prefix + "_SECRET_KEY": "minio-iam-keys-volsync-" + group,
                })
        self.assertEqual(len(schedules), len(SOURCES))
