#!/bin/bash
# Init 2 (kubectl, own ServiceAccount): scale the twin to 0 and wait until its pod is gone (HA rewrites .storage on
# shutdown, so nothing may write the PVC before that). No HelmRelease suspend: the twin HelmRelease has no
# driftDetection, so helm-controller never puts the replicas back while this runs.
# Fail closed: a kubectl error is never read as "pod gone", and on ANY failure or SIGTERM (Job deadline) the twin is
# scaled back up before this container ends, so a failed run never leaves the twin at 0.
set -uo pipefail
NS=ha-twin
POLL=${STOP_POLL:-3}
ok=0
rescue() {
  rc=$?
  trap - EXIT TERM INT
  if [ "$ok" != 1 ]; then
    echo "stop failed (rc $rc): scaling the twin back up"
    kubectl -n "$NS" patch deploy/ha-twin --subresource=scale --type merge -p '{"spec":{"replicas":1}}' || echo "scale up failed"
  fi
  exit "$rc"
}
trap rescue EXIT
trap 'exit 143' TERM INT
kubectl -n "$NS" patch deploy/ha-twin --subresource=scale --type merge -p '{"spec":{"replicas":0}}' || exit 1
for _ in $(seq 1 60); do
  pods=$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=ha-twin -o name) || { echo "cannot list the twin pods"; exit 1; }
  [ -z "$pods" ] && { echo "twin pod gone"; ok=1; exit 0; }
  sleep "$POLL"
done
echo "twin pod still present after 180s"; exit 1
