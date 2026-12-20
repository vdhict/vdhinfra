#!/bin/bash
# Init 2 (kubectl, own ServiceAccount): hold Flux off the twin HelmRelease, scale the twin to 0, wait until its pod is
# gone (HA rewrites .storage on shutdown, so nothing may write the PVC before that).
set -euo pipefail
NS=ha-twin
kubectl -n "$NS" patch helmreleases.helm.toolkit.fluxcd.io ha-twin --type merge -p '{"spec":{"suspend":true}}'
kubectl -n "$NS" patch deploy/ha-twin --subresource=scale --type merge -p '{"spec":{"replicas":0}}'
for _ in $(seq 1 60); do
  [ -z "$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=ha-twin -o name)" ] && { echo "twin pod gone"; exit 0; }
  sleep 3
done
echo "twin pod still present after 180s"; exit 1
