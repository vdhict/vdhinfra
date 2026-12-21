#!/usr/bin/env bash
# Re-enable scheduled backups after a successful recovery.
# Run this AFTER 90-verify.sh passes cleanly.
source "$(dirname "$0")/lib.sh"
[[ ${DR_DRY_RUN:-0} != 1 ]] || exit 0
require_cluster

log "=== resuming postgres16 ScheduledBackup ==="
# The ScheduledBackup re-runs at its next cron time (02:30); nothing to do
# unless it's been suspended. Show current state:
kubectl -n database get scheduledbackup postgres16-daily -o jsonpath='{"  schedule="}{.spec.schedule}{" suspend="}{.spec.suspend}{"\n"}'

log "=== triggering immediate first post-recovery backup ==="
TS=$(date +%s)
cat <<YAML | kubectl apply -f -
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  name: postgres16-post-recovery-$TS
  namespace: database
spec:
  cluster:
    name: postgres16
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
YAML
ok "  triggered backup postgres16-post-recovery-$TS"

# Only unpause. Never set trigger.manual here: it survives Flux under our field
# manager and VolSync then ignores the schedule after one sync.
log "=== unpausing VolSync sources ==="
missing=()
for spec in "${VOLSYNC_APPS[@]}"; do
  read -r ns app pvc _ <<< "$spec"
  rs=$(kubectl -n "$ns" get replicationsource "$app" --ignore-not-found -o name)
  if [[ -z $rs ]]; then
    warn "Missing ReplicationSource $ns/$app"
    missing+=("$ns/$app(missing)")
    continue
  fi
  patch=(-n "$ns" patch replicationsource "$app" --field-manager=dr-restore --type merge
    -p '{"spec":{"paused":false}}')
  if [[ ${DR_UNPAUSE_ALL:-0} != 1 ]]; then
    restored=$(kubectl -n "$ns" get pvc "$pvc" --ignore-not-found -o jsonpath='{.metadata.annotations.dr\.vdhinfra/restored}')
    if [[ -z $restored ]]; then
      warn "Not touching $ns/$app: no restored marker (immich-db is always restored by hand through CNPG). After verification run DR_UNPAUSE_ALL=1 $0 to resume all."
      printf 'kubectl' >&2
      printf ' %q' "${patch[@]}" >&2
      printf '\n' >&2
      continue
    fi
  fi
  kubectl "${patch[@]}" >/dev/null
  echo "  unpaused $ns/$app"
done

# One source that does not run on its schedule makes this script fail, by name.
sources=$(kubectl get replicationsource -A -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}{" "}{.spec.paused}{" "}{.spec.trigger.manual}{"\n"}{end}')
stuck=$(awk -F'[ ]' '$2 == "true" {printf " %s(paused)", $1} $3 != "" {printf " %s(manual)", $1}' <<< "$sources")
if (( ${#missing[@]} )); then
  stuck="$stuck ${missing[*]}"
fi
if [[ -n $stuck ]]; then
  err "Still not backing up:$stuck"
  err "paused: finish the restore, then patch spec.paused=false. manual: remove spec.trigger.manual."
  fatal "Backups are not fully resumed."
fi
ok "all sources unpaused and on their schedule. Check after an hour that each has a new lastSyncTime."
