#!/usr/bin/env bash
# chg-2026-11-28-104 C10: restart the shared VolSync controller once, to drop
# the stale in-memory gauges forgejo-restore-t6 (09-18) and forgejo-drill
# (this drill). Separate from the teardown (Argus C6d). Runs only at minute
# 40-54 UTC and only with 0 active VolSync mover Jobs; else exits 3 (rerun).
set -uo pipefail
kubectl get ns forge-drill >/dev/null 2>&1 && { echo "refuse: drill ns still present, run teardown first"; exit 2; }
m=$(date -u +%M); m=$((10#$m))
(( m >= 40 && m <= 54 )) || { echo "outside :40-:54 (minute $m)"; exit 3; }
act=$(kubectl get jobs -A -l app.kubernetes.io/created-by=volsync -o json | jq '[.items[] | select((.status.active // 0) > 0)] | length')
[ "$act" -eq 0 ] || { echo "active volsync jobs: $act"; exit 3; }
echo "pre: minute=$m active_jobs=0 pod=$(kubectl -n storage get pods -l app.kubernetes.io/name=volsync -o name)"
kubectl -n storage rollout restart deployment/volsync
kubectl -n storage rollout status deployment/volsync --timeout=5m
echo "post: pod=$(kubectl -n storage get pods -l app.kubernetes.io/name=volsync -o name) ready=$(kubectl -n storage get deploy volsync -o jsonpath='{.status.readyReplicas}/{.spec.replicas}') restartedAt=$(kubectl -n storage get deploy volsync -o jsonpath='{.spec.template.metadata.annotations.kubectl\.kubernetes\.io/restartedAt}')"
