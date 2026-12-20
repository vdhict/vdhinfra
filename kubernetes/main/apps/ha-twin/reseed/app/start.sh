#!/bin/bash
# Main container (kubectl, own ServiceAccount): always scale the twin back up and resume Flux; only on a good load
# record the seed age for the gates, and wait for Available. Exit 1 when the load failed, so the Job is red.
set -uo pipefail
NS=ha-twin
kubectl -n "$NS" patch deploy/ha-twin --subresource=scale --type merge -p '{"spec":{"replicas":1}}' || { echo "scale up failed"; exit 1; }
kubectl -n "$NS" patch helmreleases.helm.toolkit.fluxcd.io ha-twin --type merge -p '{"spec":{"suspend":false}}' || exit 1
st=$(cat /work/status 2>/dev/null || echo missing)
[ "$st" = ok ] || { echo "seed load status: $st (twin restarted on its old config)"; exit 1; }
t=$(date -d "$(cat /work/seed.modified)" +%s) || { echo "cannot parse seed time"; exit 1; }
kubectl -n "$NS" patch configmap ha-twin-seed-state --type merge -p "{\"data\":{\"time\":\"$t\",\"loaded\":\"$(date +%s)\"}}" || exit 1
# get only (the Role has no watch): poll the Deployment instead of `kubectl wait`
for _ in $(seq 1 60); do
  [ "$(kubectl -n "$NS" get deploy ha-twin -o jsonpath='{.status.availableReplicas}')" = 1 ] && { echo "reseed done: seed time $t"; exit 0; }
  sleep 5
done
echo "twin not Available in 300s"; exit 1
