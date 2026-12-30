"""Offline DR tests. Only local Flux builds may reach the real CLI."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
DR = ROOT / "hack/disaster-recovery"
FLUX = shutil.which("flux")
FAKE = r'''#!/usr/bin/env bash
set -eu
echo "${0##*/} $*" >> "$LOG"
if [[ $0 == */flux ]]; then
  if [[ $1 == build && " $* " == *" --dry-run "* ]]; then
    exec "$REAL_FLUX" "$@"
  fi
  exit 0
fi
case "$*" in
  *"get pvc "*"annotations"*) if [[ -f $LOG.$5 ]]; then yq '.metadata.annotations."dr.vdhinfra/restored" // ""' "$LOG.$5"; fi ;;
  *"get pvc "*"phase"*) echo Bound ;;
  *"get pvc "*) if [[ -f $LOG.$5 && -z ${LOST:-} ]]; then cat "$LOG.$5"; elif [[ -z ${ABSENT:-} ]]; then echo '{"spec":{"resources":{"requests":{"storage":"75Gi"}}}}'; elif [[ $* != *--ignore-not-found* ]]; then exit 1; fi ;;
  *"get secret "*) if [[ -z ${MISSING:-} ]]; then echo secret/exists; fi ;;
  *"wait --for=create"*) if [[ -n ${TIMEOUT:-} && $* == *"$TIMEOUT"* ]]; then exit 1; fi ;;
  *"get replicationsource -A "*) printf '%b' "${SOURCES:-}" ;;
  *"get helmrelease "*) echo "${HR_SUSPEND:-}" ;;
  *"get replicationsource "*) if [[ -n ${NOCRD:-} ]]; then exit 1; elif [[ $* != *" plex "* ]]; then echo present; fi ;;
  *"get deployment "*|*"get statefulset "*) echo "${COUNT-3}" ;;
  *"rollout status "*) exit "${ROLLOUT:-0}" ;;
  *"get pods "*) echo '{"items":[]}' ;;
  *"get replicationdestination "*"lastManualSync"*) yq '.spec.trigger.manual' "$LOG.ReplicationDestination" ;;
  *"get replicationdestination "*"latestMoverStatus"*) echo "${MOVER:-Selected restic snapshot with id: abc}" ;;
  *"get replicationdestination "*) echo restored ;;
  *" logs "*) printf '%b' "${BACKUP_LOG-old\n20260407T160846\n}" ;;
  *"-f -"*)
    data=$(cat)
    kind=$(yq '.kind' <<< "$data")
    echo "$kind" >> "$LOG"
    echo "$data" > "$LOG.$kind"
    if [[ $kind == PersistentVolumeClaim ]]; then echo "$data" > "$LOG.$(yq '.metadata.name' <<< "$data")"; fi
    if [[ $kind == Pod ]]; then echo pod/restic-list-test; fi ;;
esac
'''


def yaml(data):
    return json.loads(subprocess.check_output(["yq", "-o=json", "."], input=data, text=True))


@unittest.skipUnless(FLUX and shutil.which("yq"), "requires flux and mikefarah yq v4 on PATH")
class Restore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "calls"
        for tool in ("flux", "kubectl"):
            path = self.log.with_name(tool)
            path.write_text(FAKE)
            path.chmod(0o755)
        self.env = dict(os.environ, PATH=tmp.name + ":" + os.environ["PATH"],
                        LOG=str(self.log), REAL_FLUX=FLUX, FORCE="1", DR_DRY_RUN="0",
                        DR_STATE_DIR=tmp.name + "/state", DR_RESTORE_AS_OF="2025-01-02T03:04:05Z",
                        DR_USE_TABLE_SIZE="0", DR_REPLACE_RESTORED="0", DR_UNPAUSE_ALL="0",
                        DR_NO_RESUME="0", KUBECONFIG="/dev/null")

    def script(self, *args, fail=False, **env):
        self.log.write_text("")
        result = subprocess.run(args, cwd=ROOT, env=self.env | env, text=True,
                                capture_output=True, timeout=50)
        self.assertEqual(result.returncode == 0, not fail, result.stderr)
        self.messages = result.stderr
        self.calls = self.log.read_text()
        return result.stdout

    def restore(self, app, **env):
        return self.script(DR / "30-restore-volsync-app.sh", app, **env)

    def manifest(self, kind):
        return yaml(self.log.with_suffix("." + kind).read_text())

    def test_inventory(self):
        rows = self.script("bash", "-c", """
          source hack/disaster-recovery/lib.sh
          for row in "${VOLSYNC_APPS[@]}"; do
            read -r _ name _ <<< "$row"
            lookup_app "$name"
            render_app
            echo "$ns $app $repo $(yq '.moverSecurityContext.runAsUser' <<< "$restic")"
          done
        """).splitlines()
        inventory = []
        for row in rows:
            ns, app, repo, uid = row.split()
            bucket = {"mypka": "mypka-volsync", "family-ai": "family-ai-volsync",
                      "devtools": "forge-volsync"}.get(ns, "volsync")
            self.assertEqual(repo, ("volsync" if app == "keukenbord" else bucket) + "/" + app)
            self.assertTrue(uid.isdigit(), row)
            inventory.append((ns, app))

        # Discover installs independently, including nested profile overlays.
        installs = set()
        for file in (ROOT / "kubernetes").glob("*/apps/**/*.yaml"):
            if re.search(r"^\s*(?:- .*components/volsync\s*$|kind:\s*ReplicationSource\s*$)",
                         file.read_text(), re.M):
                installs.add(next(p / "install.yaml" for p in file.parents
                                  if (p / "install.yaml").exists()))
        sources = []
        for install in sorted(installs):
            names = subprocess.check_output([
                "yq", "-N", 'select(.kind=="Kustomization") | [.metadata.name,.spec.path] | @tsv',
                install], text=True)
            for entry in names.strip().splitlines():
                if not entry.strip():
                    continue
                ks, path = entry.split()
                build = self.script("flux", "build", "kustomization", ks, "--path", path,
                                    "--kustomization-file", install, "--dry-run")
                found = subprocess.check_output([
                    "yq", "-N", 'select(.kind=="ReplicationSource") | [.metadata.namespace,.metadata.name] | @tsv'],
                    text=True, input=build)
                sources.extend(tuple(line.split()) for line in found.splitlines() if line.strip())
        self.assertCountEqual(inventory, sources)

    def test_tenant_rejects_mirrored_path(self):
        self.script("bash", "-c", """
          source hack/disaster-recovery/lib.sh
          lookup_app teamregie
          flux() { command flux "$@" | sed 's@/mypka-volsync/teamregie@/volsync/teamregie@g'; }
          render_app
        """, fail=True)
        self.assertIn("Expected repository mypka-volsync/teamregie", self.messages)
        self.assertNotIn("kubectl", self.calls)

    def test_workloads(self):
        rows = self.script("bash", "-c", """
          source hack/disaster-recovery/lib.sh
          for row in "${VOLSYNC_APPS[@]}"; do
            read -r _ name _ <<< "$row"
            lookup_app "$name"
            [[ $owner == helm || $owner == git ]] || continue
            render_app
            echo "$workload $kind $replicas"
            yq -N -o=json -I=0 'select(.kind == "Deployment" or .kind == "StatefulSet" or .kind == "HelmRelease")' <<< "$rendered"
          done
        """).splitlines()
        listed, checked = [], []
        for row in rows:
            if not row.startswith("{"):
                name, kind, replicas = row.split()
                listed.append(name)
                continue
            obj = json.loads(row)
            object_name = obj["metadata"]["name"]
            if obj["kind"] == "HelmRelease":
                # app-template names the workload <release>-<suffix> when a controller has a suffix
                controllers = obj["spec"].get("values", {}).get("controllers", {})
                if len(controllers) == 1 and "suffix" in next(iter(controllers.values())):
                    object_name += "-" + next(iter(controllers.values()))["suffix"]
            if object_name != name:
                continue
            checked.append(name)
            spec = obj["spec"]
            if obj["kind"] == "HelmRelease":
                values = spec["values"]
                if name == "forgejo":
                    controller = {"replicas": values["replicaCount"]}
                else:
                    controller, = values["controllers"].values()
                expected = controller.get("type", "deployment"), controller.get("replicas", 1)
            else:
                expected = obj["kind"].lower(), spec.get("replicas", 1)
            self.assertEqual((kind, int(replicas)), expected, name)
        self.assertCountEqual(checked, listed)

    def test_a_replicas(self):
        self.script(DR / "15-pause-stateful.sh")
        self.script(DR / "15-pause-stateful.sh", COUNT="0")
        self.restore("esphome", COUNT="0")
        self.assertIn("--replicas=3", self.calls)
        self.assertIn("rollout status deployment/esphome-web --timeout=600s", self.calls)
        self.restore("zwave-js-ui", COUNT="", TIMEOUT="statefulset/zwave-js-ui", fail=True)
        self.assertIn("wait --for=create statefulset/zwave-js-ui --timeout=600s", self.calls)
        self.assertNotIn("Restored", self.messages)

    def test_b_snapshot(self):
        for stamp in ("", "2025-01-02T03:04:05", "2099-01-02T03:04:05Z", "2025-02-30T00:00:00Z"):
            self.restore("esphome", DR_RESTORE_AS_OF=stamp, fail=True)
            self.assertIn("restic-list.sh esphome", self.messages)
            self.assertNotRegex(self.calls, r"\b(apply|create|delete|patch|scale|suspend|resume)\b")
        self.script(DR / "15-pause-stateful.sh")
        self.assertIn("patch replicationsource immich-db", self.calls)
        stamp = "2025-01-02T03:04:05+02:00"
        self.restore("esphome", DR_RESTORE_AS_OF=stamp)
        self.assertEqual(self.manifest("ReplicationDestination")["spec"]["restic"]["restoreAsOf"], stamp)
        self.assertLess(self.calls.index('"paused":true'), self.calls.index("flux suspend"))
        self.assertLess(self.calls.index("rollout status"), self.calls.index('"paused":false'))

    def test_c_size(self):
        self.restore("esphome", ABSENT="1", fail=True)
        self.assertNotRegex(self.calls, r"\b(apply|create|delete|patch|scale|suspend|resume)\b")
        self.restore("esphome")
        self.restore("esphome", ABSENT="1", LOST="1")
        self.assertEqual(self.manifest("ReplicationDestination")["spec"]["restic"]["capacity"], "75Gi")

    def test_d_retry(self):
        self.restore("esphome", DR_NO_RESUME="1")
        self.assertNotIn("Restored", self.messages)
        self.assertNotIn("--replicas=3", self.calls)
        self.assertEqual(self.manifest("PersistentVolumeClaim")["metadata"]["annotations"]["dr.vdhinfra/restored"],
                         self.env["DR_RESTORE_AS_OF"])
        self.restore("esphome", DR_NO_RESUME="1", DR_RESTORE_AS_OF="")
        self.assertNotRegex(self.calls, r"\b(apply|create|delete|patch|scale|suspend|resume|wait)\b")
        self.restore("esphome", DR_RESTORE_AS_OF="", COUNT="0", ROLLOUT="1", fail=True)
        self.assertNotIn('"paused":false', self.calls)
        self.restore("esphome", DR_RESTORE_AS_OF="", COUNT="0")
        self.assertNotIn("delete pvc", self.calls)
        self.assertNotIn("ReplicationDestination", self.calls)
        self.assertIn("delete replicationdestination esphome-dst --ignore-not-found", self.calls)
        self.assertIn("--replicas=3", self.calls)
        self.assertIn("Restored", self.messages)
        self.restore("esphome", DR_REPLACE_RESTORED="1")
        self.assertIn("delete pvc", self.calls)

    def test_flux_keeps_marker_and_pause(self):
        # Flux takes over (and drops) fields whose manager name starts with "kubectl".
        self.restore("esphome", DR_NO_RESUME="1")
        for call in [c for c in self.calls.splitlines() if " create -f -" in c or "patch replicationsource" in c]:
            self.assertIn("--field-manager=dr-restore", call)
        self.assertIn("kubectl create --field-manager=dr-restore", self.calls)

    def test_pause_without_volsync_crd(self):
        self.script(DR / "15-pause-stateful.sh", NOCRD="1")
        self.assertIn("flux suspend ks esphome", self.calls)
        self.assertIn("rerun", self.messages)
        self.script(DR / "15-pause-stateful.sh")
        self.assertLess(self.calls.index("flux suspend"), self.calls.index("patch replicationsource"))

    def test_1_no_manual_trigger(self):
        # A manual trigger owned by dr-restore survives Flux and overrides the schedule for ever.
        self.script(DR / "95-resume-backups.sh", DR_UNPAUSE_ALL="1", fail=True)  # plex has no source
        self.assertIn('"paused":false', self.calls)
        self.assertNotIn('"trigger"', self.calls)

    def test_2_other_moment(self):
        self.restore("esphome", DR_NO_RESUME="1")
        for resume in ("1", "0"):
            self.restore("esphome", DR_NO_RESUME=resume, DR_RESTORE_AS_OF="2024-12-31T00:00:00Z", fail=True)
            self.assertIn("DR_REPLACE_RESTORED=1", self.messages)
            self.assertNotIn("Restored", self.messages)
            self.assertNotRegex(self.calls, r"\b(apply|create|delete|patch|scale|suspend|resume)\b")

    def test_3_kept_off(self):
        for env in (dict(HR_SUSPEND="true", COUNT="0"), dict(COUNT="0")):
            self.restore("zigbee2mqtt", DR_REPLACE_RESTORED="1", **env)
            self.assertIn("PersistentVolumeClaim", self.calls)
            self.assertNotIn("--replicas=1", self.calls)
            self.assertNotIn("rollout status", self.calls)
            self.assertNotIn("Restored", self.messages)
            self.assertIn("left off", self.messages)
        # A suspended HelmRelease also wins over a remembered count.
        self.restore("esphome", HR_SUSPEND="true")
        self.assertNotIn("--replicas=3", self.calls)
        self.assertIn("left off", self.messages)

    def test_4_stuck_sources(self):
        self.script(DR / "95-resume-backups.sh", DR_UNPAUSE_ALL="1", fail=True, SOURCES=
                    "photos/immich-db true \nmedia/plex  post-recovery-1\nvikunja/vikunja false \n")
        self.assertIn("photos/immich-db", self.messages)
        self.assertIn("media/plex", self.messages)
        self.assertNotIn("vikunja/vikunja", self.messages.split("Still not backing up")[1])

    def test_preview(self):
        self.restore("esphome", DR_DRY_RUN="1", DR_RESTORE_AS_OF="", ABSENT="1")
        self.assertIn("restic-list.sh esphome", self.messages)
        self.assertIn("1Gi", self.messages)
        self.assertFalse(Path(self.env["DR_STATE_DIR"]).exists())
        for app, uid in (("plex", 1000), ("jellyfin", 1000), ("hermes-profiel-4", 10000),
                         ("open-webui", 0), ("ntfy", 2000)):
            rd = yaml(self.restore(app, DR_DRY_RUN="1", ABSENT="1", MISSING="1"))
            self.assertNotRegex(self.calls, r"\b(apply|create|delete|patch|scale|suspend|resume)\b")
            spec = rd["spec"]["restic"]
            self.assertEqual(spec["moverSecurityContext"]["runAsUser"], uid)
            if app == "plex":
                self.assertEqual(spec["capacity"], "75Gi")
            if app.startswith("hermes"):
                self.assertEqual(spec["capacity"], "2Gi")
                self.assertIn("moverResources", spec)
        self.assertTrue(spec["moverPodLabels"])
        self.assertEqual(spec["moverSecurityContext"]["seccompProfile"]["type"], "RuntimeDefault")

    def test_replace(self):
        self.restore("esphome", MISSING="1")
        steps = ["get pvc", "ExternalSecret", "wait --for=create", "ReplicationDestination",
                 "readyToUse", "--replicas=0", "get pods", "delete pvc", "PersistentVolumeClaim",
                 "flux resume", "--replicas=3", "rollout status"]
        indices = [self.calls.index(step) for step in steps]
        self.assertEqual(indices, sorted(indices))
        self.assertEqual(self.manifest("ReplicationDestination")["spec"]["restic"]["capacity"], "75Gi")
        meta = self.manifest("PersistentVolumeClaim")["metadata"]
        self.assertEqual(meta["annotations"]["meta.helm.sh/release-name"], "esphome")

    def test_abort(self):
        self.restore("immich-db", fail=True)
        self.assertFalse(self.calls)
        self.restore("plex", MISSING="1", TIMEOUT="plex", fail=True)
        self.assertNotIn("delete", self.calls)

    def test_empty_repository(self):
        self.restore("esphome", MOVER="No eligible snapshots found", fail=True)
        self.assertNotIn("delete pvc", self.calls)
        self.assertNotIn("--replicas=0", self.calls)

    def test_bash32(self):
        for script in DR.glob("*.sh"):
            self.assertNotRegex(script.read_text(), r"(?m)^\s*(declare|local) -A", script.name)

    def test_shared(self):
        self.restore("hermes-profiel-1", ABSENT="1", DR_USE_TABLE_SIZE="1", COUNT="")
        self.assertNotIn("Restored", self.messages)
        self.assertNotIn("flux resume", self.calls)
        self.assertNotIn("meta.helm.sh/release-name", self.manifest("PersistentVolumeClaim")["metadata"]["annotations"])
        self.script(DR / "30-restore-volsync-all.sh", MISSING="1", TIMEOUT="hermes-profiel-2", fail=True)
        self.assertNotIn("flux resume ks family-ai-hermes", self.calls)
        self.assertNotIn("flux resume ks immich-db", self.calls)
        self.assertGreater(self.calls.index("flux resume"), self.calls.rindex("PersistentVolumeClaim"))

    def test_evcc_state(self):
        self.restore("evcc-state", ABSENT="1", MISSING="1", DR_USE_TABLE_SIZE="1", COUNT="")
        claim = self.manifest("PersistentVolumeClaim")
        self.assertEqual(claim["metadata"]["annotations"]["meta.helm.sh/release-name"], "evcc")
        self.assertEqual(claim["spec"]["resources"]["requests"]["storage"], "64Mi")
        self.assertIn("get helmrelease evcc ", self.calls)
        self.assertIn("Missing sibling PVC evcc-data", self.messages)
        self.assertNotIn("flux resume", self.calls)

    def test_manual_sources(self):
        for name in ("node-red-config", "influxdb-influxdb2", "family-cloud-digest-state",
                     "hermes-cloud-spend-shared", "hermes-profiel-cloud-spend-3", "teamregie", "print3d-work"):
            with self.subTest(name=name):
                self.restore(name, fail=True)
                self.assertEqual(self.calls, "")
                self.assertRegex(self.messages, "manual recovery|tenant repo")

    def test_batch(self):
        self.script(DR / "15-pause-stateful.sh")
        self.assertEqual(self.calls.count("flux suspend ks family-ai-hermes"), 1)
        self.assertIn("flux suspend ks immich-db", self.calls)
        self.script(DR / "30-restore-volsync-all.sh", ABSENT="1", MISSING="1", DR_USE_TABLE_SIZE="1")
        self.assertEqual(self.calls.count("flux resume ks family-ai-hermes"), 1)
        self.assertEqual(self.calls.count("flux resume ks "), 25)
        self.assertEqual(self.calls.count("ExternalSecret"), 30)
        self.assertEqual(self.calls.count("rollout status"), 30)
        self.assertEqual(self.calls.count("PersistentVolumeClaim"), 30)
        self.script(DR / "95-resume-backups.sh", fail=True)
        self.assertIn("media/plex(missing)", self.messages)
        self.assertNotIn("patch replicationsource plex", self.calls)
        self.assertNotIn("patch replicationsource immich-db", self.calls)
        self.assertIn("DR_UNPAUSE_ALL=1", self.messages)
        self.assertEqual(self.calls.count("patch replicationsource "), 29)
        self.script(DR / "95-resume-backups.sh", DR_UNPAUSE_ALL="1", fail=True)
        self.assertEqual(self.calls.count("patch replicationsource "), 47)

    def test_list(self):
        self.script(DR / "restic-list.sh", "ntfy")
        pod = self.manifest("Pod")
        self.assertEqual(pod["metadata"]["namespace"], "ntfy")
        container = pod["spec"]["containers"][0]
        self.assertEqual(container["command"], ["restic", "snapshots"])
        self.assertEqual(container["envFrom"][0]["secretRef"]["name"], "ntfy-volsync-secret")
        self.assertIn("delete pod/restic-list-test", self.calls)

    def test_postgres_latest_backup(self):
        # The helper starts a Pod with the MinIO Secret through envFrom and prints the ID it logs.
        helper = DR / "latest-postgres-backup.sh"
        self.assertEqual(self.script(helper, BACKUP_LOG="20260407T160846\n").strip(), "20260407T160846")
        pod = self.manifest("Pod")
        self.assertEqual(pod["metadata"]["namespace"], "storage")
        self.assertEqual(pod["metadata"]["generateName"], "dr-list-bk-")
        container = pod["spec"]["containers"][0]
        self.assertEqual(container["envFrom"][0]["secretRef"]["name"], "minio-secret")
        self.assertIn("mc --config-dir /tmp/mc ls local/cnpg-backups/postgres16/postgres16/base/", container["args"][0])
        self.assertIn("delete pod/restic-list-test", self.calls)
        # Not an ID: the helper refuses and still removes the Pod.
        self.script(helper, fail=True, BACKUP_LOG="Error: no such bucket\n")
        self.assertIn("delete pod/restic-list-test", self.calls)
        self.assertEqual(yaml(self.script(helper, DR_DRY_RUN="1"))["kind"], "Pod")

    def test_postgres_restore_uses_the_helper(self):
        # 20-restore-postgres.sh found no backup before: a Job without the Secret and a selector with a wildcard.
        text = (DR / "20-restore-postgres.sh").read_text()
        self.assertIn("latest-postgres-backup.sh", text)
        self.assertNotIn("job-name=dr-list-bk-*", text)
        self.assertNotIn("create job", text)


APPS = ROOT / "kubernetes/main/apps"


def documents(*paths):
    return json.loads(subprocess.check_output(["yq", "ea", "-o=json", "[.]", *paths]))


@unittest.skipUnless(shutil.which("yq"), "requires mikefarah yq v4 on PATH")
class RestoreDrillTest(unittest.TestCase):
    def check_drill(self, source, store, drill):
        name = source["metadata"]["name"]
        spec = drill["spec"]
        self.assertNotIn("plugins", spec)
        self.assertNotIn("backup", spec)
        self.assertEqual(drill["metadata"]["name"], name + "-drill")
        self.assertEqual(spec["instances"], 1)
        self.assertIs(spec["enablePDB"], False)
        for key in ("imageName", "postgresql"):
            self.assertEqual(spec[key], source["spec"][key])
        self.assertTrue(spec["monitoring"]["enablePodMonitor"])

        external, = spec["externalClusters"]
        self.assertEqual(spec["bootstrap"], {"recovery": {"source": external["name"]}})
        plugin = external["plugin"]
        self.assertEqual(plugin["name"], "barman-cloud.cloudnative-pg.io")
        self.assertEqual(store["metadata"]["name"], name)
        self.assertEqual(plugin["parameters"], {"serverName": name, "barmanObjectName": name})

    def test_restore_drills(self):
        for path in ("database/postgres16", "devtools/forge-pg", "photos/immich-db"):
            with self.subTest(path=path):
                src = APPS / path / "app"
                source = documents(src / "cluster.yaml")[0]
                store, = documents(src / "objectstore.yaml")
                name = source["metadata"]["name"]
                app = src.parent.parent / f"{name}-restore-drill" / "app"
                kustomization, = documents(app / "kustomization.yaml")
                objects = documents(*(app / resource for resource in kustomization["resources"]))
                kinds = ["Cluster"]
                if name == "immich-pg":
                    kinds.append("CiliumNetworkPolicy")
                self.assertCountEqual([obj["kind"] for obj in objects], kinds)
                drill = next(obj for obj in objects if obj["kind"] == "Cluster")
                self.check_drill(source, store, drill)

    def test_rejects_plugins(self):
        src = APPS / "database/postgres16/app"
        source = documents(src / "cluster.yaml")[0]
        store, = documents(src / "objectstore.yaml")
        drill, = documents(APPS / "database/postgres16-restore-drill/app/cluster.yaml")
        drill["spec"]["plugins"] = source["spec"]["plugins"]
        with self.assertRaisesRegex(AssertionError, "plugins"):
            self.check_drill(source, store, drill)


if __name__ == "__main__":
    unittest.main()
