#!/usr/bin/env bash
# Restore proof of the PRD kitchen board backup (tsk-2026-12-22-515). Prints counts only, never content.
#   count live -> run a backup now -> count live again (must be equal, else the board was in use: exit 2, run again)
#   -> restore into the temporary PVC keukenbord-restore-proof -> count there -> compare -> remove everything temporary.
# The live volume is only read. Exit 0 = PASS.
set -euo pipefail
NS=mypka APP=keukenbord T=keukenbord-restore-proof
RUN="proof-$(date -u +%Y%m%dT%H%M%SZ)"
k() { kubectl -n "$NS" "$@"; }

# Files (a passing SQLite journal is not a file of ours), integrity, rows per table; readonly unless RW=1.
COUNT='import {Database} from "bun:sqlite"; import {readdirSync} from "node:fs";
const n = readdirSync("/data", {recursive: true, withFileTypes: true}).filter(e => e.isFile() && !e.name.endsWith("-journal")).length;
const db = process.env.RW ? new Database("/data/gezin.sqlite", {readwrite: true, create: false}) : new Database("/data/gezin.sqlite", {readonly: true});
db.exec("PRAGMA busy_timeout=5000");
console.log("files=" + n);
console.log("integrity=" + Object.values(db.query("PRAGMA integrity_check").get())[0]);
const t = db.query("SELECT name FROM sqlite_master WHERE type=\x27table\x27 AND name NOT LIKE \x27sqlite_%\x27 ORDER BY name").all();
for (const {name} of t) console.log("rows." + name + "=" + db.query("SELECT count(*) AS c FROM \"" + name + "\"").get().c);
console.log("tables=" + t.length);'
live() { k exec "deploy/$APP" -c bord -- bun -e "$COUNT"; }

cleanup() {
  k patch replicationsource "$APP" --type merge -p '{"spec":{"trigger":{"manual":null}}}' >/dev/null || true
  k delete pod "$T" --ignore-not-found --wait=true >/dev/null || true
  k delete replicationdestination "$T" --ignore-not-found --wait=true >/dev/null || true
  k delete pvc "$T" --ignore-not-found --wait=true --timeout=120s >/dev/null || true
  for _ in $(seq 1 24); do
    left=$(k get pod,job,pvc,replicationdestination -o name | grep -F "$T" || true)
    [ -z "$left" ] && { echo "cleanup: nothing temporary left"; return 0; }
    sleep 5
  done
  echo "cleanup: STILL THERE: $left" >&2
}
wait_manual() {  # kind name
  for _ in $(seq 1 120); do
    [ "$(k get "$1" "$2" -o jsonpath='{.status.lastManualSync}')" = "$RUN" ] && return 0
    sleep 5
  done
  echo "$1/$2: no finished run within 10 minutes" >&2; return 1
}

IMG=$(k get deploy "$APP" -o jsonpath='{.spec.template.spec.containers[?(@.name=="bord")].image}')
case "$IMG" in *@sha256:*) ;; *) echo "board image is not pinned by digest" >&2; exit 1 ;; esac
trap cleanup EXIT
before=$(live)
k patch replicationsource "$APP" --type merge -p "{\"spec\":{\"trigger\":{\"manual\":\"$RUN\"}}}" >/dev/null
wait_manual replicationsource "$APP"
result=$(k get replicationsource "$APP" -o jsonpath='{.status.latestMoverStatus.result}')
echo "backup: ${result:-no result} at $(k get replicationsource "$APP" -o jsonpath='{.status.lastSyncTime}')"
[ "$result" = Successful ] || exit 1
after=$(live)
[ "$before" = "$after" ] || { echo "the board changed during the backup; run again" >&2; exit 2; }

k create -f - >/dev/null <<Y
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: $T}
spec:
  accessModes: [ReadWriteMany]
  storageClassName: rook-ceph-filesystem
  resources: {requests: {storage: 1Gi}}
---
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata: {name: $T}
spec:
  trigger: {manual: $RUN}
  restic:
    repository: $APP-volsync-secret
    copyMethod: Direct
    destinationPVC: $T
    cacheAccessModes: [ReadWriteOnce]
    cacheCapacity: 1Gi
    cacheStorageClassName: openebs-hostpath
    cleanupCachePVC: true
    moverSecurityContext: {runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000, runAsNonRoot: true, seccompProfile: {type: RuntimeDefault}}
    moverPodLabels: {vdhinfra.io/role: keukenbord-volsync-mover}
    moverResources: {requests: {cpu: 25m, memory: 128Mi}, limits: {memory: 512Mi}}
Y
wait_manual replicationdestination "$T"
echo "restore: $(k get replicationdestination "$T" -o jsonpath='{.status.latestMoverStatus.result}')"

COUNT="$COUNT" python3 -I - "$T" "$IMG" <<'P' | k create -f - >/dev/null
import json, os, sys
t, img = sys.argv[1:]
print(json.dumps({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": t}, "spec": {
  "restartPolicy": "Never", "automountServiceAccountToken": False, "enableServiceLinks": False,
  "imagePullSecrets": [{"name": "cluster-wires-pull-v8"}],
  "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000, "fsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
  "containers": [{"name": "count", "image": img, "command": ["bun", "-e", os.environ["COUNT"]], "env": [{"name": "RW", "value": "1"}],
    "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
    "resources": {"requests": {"cpu": "25m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
    "volumeMounts": [{"name": "data", "mountPath": "/data"}, {"name": "tmp", "mountPath": "/tmp"}]}],
  "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": t}}, {"name": "tmp", "emptyDir": {}}]}}))
P
k wait "pod/$T" --for=jsonpath='{.status.phase}'=Succeeded --timeout=180s >/dev/null || { echo "count pod did not succeed" >&2; exit 1; }
restored=$(k logs "$T")

echo "live:";     sed 's/^/  /' <<<"$after"
echo "restored:"; sed 's/^/  /' <<<"$restored"
grep -qx 'integrity=ok' <<<"$restored" && [ "$after" = "$restored" ] && echo "RESTORE PROOF PASS" || { echo "RESTORE PROOF FAIL"; exit 1; }
