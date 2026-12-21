#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
lookup_app "${1:-}"
[[ $owner != cnpg ]] || fatal "$app is CNPG owned. Use the manual CNPG recovery procedure."
require_tools flux yq kubectl
render_app
kubectl get namespace "$ns" >/dev/null
live=$(kubectl -n "$ns" get pvc "$pvc" --ignore-not-found -o json)
if [[ -n $live ]]; then
  size=$(yq -e '.spec.resources.requests.storage' <<< "$live")
fi
[[ -n $size ]] || fatal "Unknown size for $ns/$pvc"

trigger="restore-$(date +%s)"
rd=$(APP="$app" NS="$ns" SIZE="$size" TRIGGER="$trigger" yq -P '
  {"apiVersion":"volsync.backube/v1alpha1","kind":"ReplicationDestination",
   "metadata":{"name": (strenv(APP) + "-dst"), "namespace":strenv(NS)},
   "spec":{"trigger":{"manual":strenv(TRIGGER)}, "restic":(. * {
     "capacity":strenv(SIZE),"copyMethod":"Snapshot","cleanupCachePVC":true,
     "cleanupTempPVC":true,"enableFileDeletion":true})}}' <<< "$restic")
existing=$(kubectl -n "$ns" get secret "$secret" --ignore-not-found -o name)
if [[ -z $existing ]]; then
  external=$(SECRET="$secret" yq -e -N '
    select(.kind == "ExternalSecret" and .spec.target.name == strenv(SECRET))' <<< "$rendered")
  log "Apply ExternalSecret and wait for $ns/$secret"
fi
log "Suspend $ks, restore snapshot, stop $workload, replace $ns/$pvc ($size, $owner), restore replicas"
if [[ ${DR_DRY_RUN:-0} == 1 ]]; then
  echo "$rd"
  exit 0
fi
if [[ -n $live ]]; then
  confirm "Delete $ns/$pvc after restoring the latest snapshot?"
fi
if [[ -z $existing ]]; then
  kubectl -n "$ns" apply -f - <<< "$external"
  kubectl -n "$ns" wait --for=create "secret/$secret" --timeout=120s
fi
flux suspend ks "$ks"

# Stage the snapshot while the old claim is still intact.
kubectl apply -f - <<< "$rd"
wait_for "$app-dst lastManualSync" \
  "kubectl -n '$ns' get replicationdestination '$app-dst' -o jsonpath='{.status.lastManualSync}'" "$trigger" 1800
# The mover initialises a missing repository and then reports success on nothing.
mover=$(kubectl -n "$ns" get replicationdestination "$app-dst" -o jsonpath='{.status.latestMoverStatus.logs}')
[[ -z $mover ]] || log "$mover"
[[ $mover != *"No eligible snapshots"* ]] || fatal "No snapshot in the repository of $app. $ns/$pvc is untouched."
snap=$(kubectl -n "$ns" get replicationdestination "$app-dst" -o jsonpath='{.status.latestImage.name}')
[[ -n $snap ]] || fatal "Missing restored snapshot"
kubectl -n "$ns" wait "volumesnapshot/$snap" --for=jsonpath='{.status.readyToUse}'=true --timeout=300s

claim=$(PVC="$pvc" NS="$ns" SIZE="$size" SNAP="$snap" OWNER="$owner" APP="$app" yq -P '
  {"apiVersion":"v1","kind":"PersistentVolumeClaim",
   "metadata":{"name":strenv(PVC),"namespace":strenv(NS)},
   "spec":{"accessModes":.accessModes,"storageClassName":.storageClassName,
     "resources":{"requests":{"storage":strenv(SIZE)}},
     "dataSource":{"apiGroup":"snapshot.storage.k8s.io","kind":"VolumeSnapshot","name":strenv(SNAP)}}}
  | (select(strenv(OWNER) == "helm") | .metadata) *= {
    "labels":{"app.kubernetes.io/managed-by":"Helm"},
    "annotations":{"meta.helm.sh/release-name":strenv(APP),"meta.helm.sh/release-namespace":strenv(NS)}}' <<< "$restic")

# No associative arrays: macOS ships bash 3.2.
replicas=()
for kind in deployment statefulset; do
  count=$(kubectl -n "$ns" get "$kind" "$workload" --ignore-not-found -o jsonpath='{.spec.replicas}')
  if [[ -n $count ]]; then
    replicas+=("$kind $count")
    kubectl -n "$ns" scale "$kind" "$workload" --replicas=0
  fi
done
if [[ -n $live ]]; then
  deadline=$((SECONDS + 300))
  while true; do
    mounts=$(kubectl -n "$ns" get pods -o json | PVC="$pvc" yq '
      [.items[].spec.volumes[]? | select(.persistentVolumeClaim.claimName == strenv(PVC))] | length')
    [[ $mounts == 0 ]] && break
    (( SECONDS < deadline )) || fatal "Pods still mount $ns/$pvc"
    sleep 5
  done
  kubectl -n "$ns" delete pvc "$pvc" --wait=true
fi
kubectl create -f - <<< "$claim"
wait_for "$ns/$pvc phase" "kubectl -n '$ns' get pvc '$pvc' -o jsonpath='{.status.phase}'" Bound
kubectl -n "$ns" delete replicationdestination "$app-dst" --wait=true
for entry in ${replicas[@]+"${replicas[@]}"}; do
  kubectl -n "$ns" scale "${entry% *}" "$workload" --replicas="${entry#* }"
done
if [[ ${DR_NO_RESUME:-0} != 1 ]]; then
  for row in "${VOLSYNC_APPS[@]}"; do
    read -r sibling_ns _ sibling sibling_ks _ <<< "$row"
    if [[ $sibling_ks == "$ks" && $sibling != "$pvc" ]] &&
       ! kubectl -n "$sibling_ns" get pvc "$sibling" >/dev/null; then
      warn "Cannot find sibling PVC $sibling. Leaving $ks suspended."
      exit 0
    fi
  done
  flux resume ks "$ks"
fi
ok "Restored $ns/$pvc"
