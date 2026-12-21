#!/bin/bash
# Main container (kubectl, own ServiceAccount): always scale the twin back up (nothing was suspended); only on a good load
# record the seed age for the gates, and wait for Available. Exit 1 when the load failed, so the Job is red.
set -uo pipefail
NS=ha-twin
kubectl -n "$NS" patch deploy/ha-twin --subresource=scale --type merge -p '{"spec":{"replicas":1}}' || { echo "scale up failed"; exit 1; }
st=$(cat /work/status 2>/dev/null || echo missing)
[ "$st" = ok ] || { echo "seed load status: $st (twin restarted on its old config)"; exit 1; }
# busybox date (alpine/k8s) rejects fractions and Z: 2026-12-21T13:39:16.58Z -> 2026-12-21 13:39:16, read as UTC
m=$(cat /work/seed.modified); m=${m%Z}; m=${m%%.*}; m=${m/T/ }
t=$(date -u -d "$m" +%s) || { echo "cannot parse seed time"; exit 1; }
kubectl -n "$NS" patch configmap ha-twin-seed-state --type merge -p "{\"data\":{\"time\":\"$t\",\"loaded\":\"$(date +%s)\"}}" || exit 1
# get only (the Role has no watch): poll the Deployment instead of `kubectl wait`
for _ in $(seq 1 60); do
  [ "$(kubectl -n "$NS" get deploy ha-twin -o jsonpath='{.status.availableReplicas}')" = 1 ] && { echo "reseed done: seed time $t"; exit 0; }
  sleep 5
done
echo "twin not Available in 300s"; exit 1
