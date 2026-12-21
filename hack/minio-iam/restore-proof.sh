#!/usr/bin/env bash
# Restore proof per app with the app's OWN (scoped) key (tsk-2026-12-16-104).
#   hack/minio-iam/restore-proof.sh <namespace> <app>
# A throwaway pod mounts <app>-volsync-secret (never printed), runs restic snapshots and a restore
# of the latest snapshot into an emptyDir, and prints counts only. Read-only against the repo.
set -euo pipefail
NS="${1:?namespace}"; APP="${2:?app}"; POD="restore-proof-$APP"
IMG='quay.io/backube/volsync:0.13.1@sha256:b2e36d392fa557383066f41828b9737cde0433250b65e1a9fc2301568979a1e4'
kubectl -n "$NS" delete pod "$POD" --ignore-not-found >/dev/null 2>&1
trap 'kubectl -n "$NS" delete pod "$POD" --ignore-not-found >/dev/null 2>&1' EXIT
kubectl -n "$NS" run "$POD" --restart=Never --image="$IMG" --quiet --overrides='{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"c","image":"'"$IMG"'","command":["/bin/bash","-c","export HOME=/tmp RESTIC_CACHE_DIR=/tmp/c; n=$(restic snapshots --json | python3 -c \"import sys,json;print(len(json.load(sys.stdin)))\" 2>/dev/null || echo 0); echo SNAPSHOTS=$n; restic restore latest --target /tmp/r >/tmp/restore.log 2>&1; echo RESTORE_RC=$?; echo FILES=$(find /tmp/r -type f | wc -l); echo BYTES=$(du -sb /tmp/r | cut -f1)"],"envFrom":[{"secretRef":{"name":"'"$APP"'-volsync-secret"}}],"volumeMounts":[{"name":"t","mountPath":"/tmp"}],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}],"volumes":[{"name":"t","emptyDir":{"sizeLimit":"2Gi"}}]}}' >/dev/null
for _ in $(seq 1 60); do p=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.status.phase}' 2>/dev/null); case "$p" in Succeeded|Failed) break;; esac; sleep 5; done
echo "== $NS/$APP restore proof (pod $p)"; kubectl -n "$NS" logs "$POD" | grep -E '^(SNAPSHOTS|RESTORE_RC|FILES|BYTES)='
[ "$p" = Succeeded ]
