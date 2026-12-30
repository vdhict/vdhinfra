#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
lookup_app "${1:-}"
[[ $owner != cnpg ]] || fatal "$app is CNPG owned. Use the manual CNPG recovery procedure."
[[ $owner != tenant ]] || fatal "$app belongs to a tenant repo ($repo). Restore by hand, see docs/runbooks/disaster-recovery.md §A.6."
[[ $owner == helm || $owner == git ]] || fatal "$ns/$pvc requires manual recovery. See docs/runbooks/disaster-recovery.md §A.6."
require_tools flux yq kubectl
kubectl get namespace "$ns" >/dev/null
live=$(kubectl -n "$ns" get pvc "$pvc" --ignore-not-found -o json)
wait_bound() {
  wait_for "$ns/$pvc phase" "kubectl -n '$ns' get pvc '$pvc' -o jsonpath='{.status.phase}'" Bound
}

finish() {
  local row sibling_ns sibling sibling_ks count resume=1 off=""
  wait_bound
  kubectl -n "$ns" delete replicationdestination "$app-dst" --ignore-not-found --wait=true
  # A suspended HelmRelease, or 0 replicas that no script remembered, is someone's
  # decision: restore the volume, leave the app off.
  local release=$app
  [[ $owner != helm ]] || release=$ks
  if [[ $(kubectl -n "$ns" get helmrelease "$release" --ignore-not-found -o jsonpath='{.spec.suspend}') == true ]]; then
    off="HelmRelease $release is suspended"
  elif [[ $(live_count) == 0 && ! -s $state_dir/$app.replicas ]]; then
    off="0 replicas and no remembered count"
  fi
  if [[ ${DR_BATCH_FINISH:-0} != 1 ]]; then
    for row in "${VOLSYNC_APPS[@]}"; do
      read -r sibling_ns _ sibling sibling_ks _ <<< "$row"
      if [[ $sibling_ks == "$ks" && $sibling != "$pvc" ]] &&
         ! kubectl -n "$sibling_ns" get pvc "$sibling" >/dev/null; then
        warn "Missing sibling PVC $sibling. Leaving $ks suspended."
        resume=0
        count=$(live_count)
        [[ -n $count || -n $off ]] || { warn "$workload is not running yet"; return 0; }
        break
      fi
    done
    if [[ $resume == 1 ]]; then
      flux resume ks "$ks"
    fi
  fi
  if [[ -n $off ]]; then
    set_paused false
    warn "Volume $ns/$pvc restored; $workload left off ($off). Start it yourself when wanted."
    return 0
  fi
  kubectl -n "$ns" wait --for=create "$kind/$workload" --timeout=600s
  count=$(live_count)
  if [[ ${count:-0} -gt 0 ]]; then
    replicas=$count
    save_state replicas "$count"
  elif [[ -s $state_dir/$app.replicas ]]; then
    replicas=$(cat "$state_dir/$app.replicas")
  fi
  kubectl -n "$ns" scale "$kind" "$workload" --replicas="$replicas"
  kubectl -n "$ns" rollout status "$kind/$workload" --timeout=600s
  set_paused false
  ok "Restored $ns/$pvc"
}

dry=${DR_DRY_RUN:-0}
marked=false
if [[ -n $live ]]; then
  marked=$(yq '.metadata.annotations | has("dr.vdhinfra/restored")' <<< "$live")
fi
if [[ $marked == true && ( ${DR_REPLACE_RESTORED:-0} != 1 || ${DR_BATCH_FINISH:-0} == 1 ) ]]; then
  marker=$(yq '.metadata.annotations."dr.vdhinfra/restored"' <<< "$live")
  if [[ -n ${DR_RESTORE_AS_OF:-} && $DR_RESTORE_AS_OF != "$marker" && ${DR_REPLACE_RESTORED:-0} != 1 ]]; then
    fatal "$ns/$pvc holds the restore of $marker, not of $DR_RESTORE_AS_OF. Nothing changed. \
Set DR_REPLACE_RESTORED=1 to replace it, or unset DR_RESTORE_AS_OF to finish the earlier restore."
  fi
  log "$ns/$pvc already has a restored volume"
  if [[ $dry != 1 && ${DR_NO_RESUME:-0} != 1 ]]; then
    finish
  fi
  exit 0
fi
[[ ${DR_BATCH_FINISH:-0} != 1 ]] || fatal "Missing restored claim $ns/$pvc"

as_of=${DR_RESTORE_AS_OF:-}
require_tools python3
if ! python3 - "$as_of" <<'PYTIME'
import datetime as dt
import re
import sys

stamp = sys.argv[1]
if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", stamp):
    sys.exit(1)
try:
    moment = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
except ValueError:
    sys.exit(1)
sys.exit(moment > dt.datetime.now(dt.timezone.utc))
PYTIME
then
  msg="Set DR_RESTORE_AS_OF to a past RFC3339 timestamp with timezone. See restic-list.sh $app"
  [[ $dry == 1 ]] || fatal "$msg"
  warn "$msg"
  as_of=""
fi

if [[ -n $live ]]; then
  size=$(yq -e '.spec.resources.requests.storage' <<< "$live")
elif [[ -s $state_dir/$app.size ]]; then
  size=$(cat "$state_dir/$app.size")
elif [[ $dry == 1 || ${DR_USE_TABLE_SIZE:-0} == 1 ]]; then
  warn "WARNING: using lib.sh table size $size for $ns/$pvc. Verify before restoring."
else
  fatal "No saved size for $ns/$pvc. Verify $size in lib.sh before setting DR_USE_TABLE_SIZE=1."
fi
[[ -n $size ]] || fatal "Unknown size for $ns/$pvc"

render_app
trigger="restore-$(date +%s)"
rd=$(AS_OF="$as_of" APP="$app" NS="$ns" SIZE="$size" TRIGGER="$trigger" yq -P '
  {"apiVersion":"volsync.backube/v1alpha1","kind":"ReplicationDestination",
   "metadata":{"name": (strenv(APP) + "-dst"), "namespace":strenv(NS)},
   "spec":{"trigger":{"manual":strenv(TRIGGER)}, "restic":(. * {
     "capacity":strenv(SIZE),"copyMethod":"Snapshot","cleanupCachePVC":true,
     "cleanupTempPVC":true,"enableFileDeletion":true})}}
  | (select(strenv(AS_OF) != "") | .spec.restic.restoreAsOf) = strenv(AS_OF)' <<< "$restic")
existing=$(kubectl -n "$ns" get secret "$secret" --ignore-not-found -o name)
if [[ -z $existing ]]; then
  external=$(SECRET="$secret" yq -e -N '
    select(.kind == "ExternalSecret" and .spec.target.name == strenv(SECRET))' <<< "$rendered")
  log "Apply ExternalSecret and wait for $ns/$secret"
fi
log "Suspend $ks, restore snapshot, stop $workload, replace $ns/$pvc ($size, $owner)"
if [[ $dry == 1 ]]; then
  echo "$rd"
  exit 0
fi
if [[ -n $live ]]; then
  confirm "Delete $ns/$pvc after restoring as of $as_of?"
  save_state size "$size"
fi
set_paused true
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
[[ $mover != *"No eligible snapshots"* ]] || fatal "No snapshot in the repository of $app. $ns/$pvc is untouched; its source stays paused and $ks suspended."
snap=$(kubectl -n "$ns" get replicationdestination "$app-dst" -o jsonpath='{.status.latestImage.name}')
[[ -n $snap ]] || fatal "Missing restored snapshot"
kubectl -n "$ns" wait "volumesnapshot/$snap" --for=jsonpath='{.status.readyToUse}'=true --timeout=300s

claim=$(AS_OF="$as_of" PVC="$pvc" NS="$ns" SIZE="$size" SNAP="$snap" OWNER="$owner" RELEASE="$ks" yq -P '
  {"apiVersion":"v1","kind":"PersistentVolumeClaim",
   "metadata":{"name":strenv(PVC),"namespace":strenv(NS)},
   "spec":{"accessModes":.accessModes,"storageClassName":.storageClassName,
     "resources":{"requests":{"storage":strenv(SIZE)}},
     "dataSource":{"apiGroup":"snapshot.storage.k8s.io","kind":"VolumeSnapshot","name":strenv(SNAP)}}}
  | (select(strenv(OWNER) == "helm") | .metadata) *= {
    "labels":{"app.kubernetes.io/managed-by":"Helm"},
    "annotations":{"meta.helm.sh/release-name":strenv(RELEASE),"meta.helm.sh/release-namespace":strenv(NS)}}
  | .metadata.annotations."dr.vdhinfra/restored" = strenv(AS_OF)' <<< "$restic")

stop_workload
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
kubectl create --field-manager=dr-restore -f - <<< "$claim"
if [[ ${DR_NO_RESUME:-0} == 1 ]]; then
  wait_bound
  ok "Replaced volume $ns/$pvc only. Workload recovery pending."
  exit 0
fi
finish
