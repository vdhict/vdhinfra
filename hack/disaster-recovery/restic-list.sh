#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
lookup_app "${1:-}"
require_tools kubectl flux yq
render_app
manifest=$(NS="$ns" yq -P '
  {"apiVersion":"v1","kind":"Pod",
   "metadata":{"generateName":"restic-list-","namespace":strenv(NS),"labels":(.moverPodLabels // {})},
   "spec":{"restartPolicy":"Never","automountServiceAccountToken":false,
     "securityContext":({"seccompProfile":{"type":"RuntimeDefault"},
        "runAsNonRoot":(.moverSecurityContext.runAsUser != 0)} * .moverSecurityContext),
     "containers":[{"name":"restic","image":"restic/restic:0.18.0",
       "command":["restic","snapshots","latest"],
       "envFrom":[{"secretRef":{"name":.repository}}],
       "env":[{"name":"RESTIC_CACHE_DIR","value":"/tmp/cache"}],
       "securityContext":{"allowPrivilegeEscalation":false,"readOnlyRootFilesystem":true,
         "capabilities":{"drop":["ALL"]}},
       "resources":(.moverResources // {}),
       "volumeMounts":[{"name":"cache","mountPath":"/tmp"}]}],
     "volumes":[{"name":"cache","emptyDir":{}}]}}' <<< "$restic")
if [[ ${DR_DRY_RUN:-0} == 1 ]]; then
  echo "$manifest"
  exit 0
fi
pod=$(kubectl -n "$ns" create -f - -o name <<< "$manifest")
trap 'kubectl -n "$ns" delete "$pod" --ignore-not-found' EXIT
kubectl -n "$ns" logs -f "$pod" --pod-running-timeout=120s
kubectl -n "$ns" wait "$pod" --for=jsonpath='{.status.phase}'=Succeeded --timeout=30s
