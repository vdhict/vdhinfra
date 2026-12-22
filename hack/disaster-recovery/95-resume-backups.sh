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
  method: barmanObjectStore
YAML
ok "  triggered backup postgres16-post-recovery-$TS"

log "=== triggering immediate VolSync sync for existing sources ==="
NOW=$(date -u +%Y-%m-%dT%H-%M-%SZ)
for spec in "${VOLSYNC_APPS[@]}"; do
  read -r ns app pvc _ <<< "$spec"
  rs=$(kubectl -n "$ns" get replicationsource "$app" --ignore-not-found -o name)
  if [[ -z $rs ]]; then
    warn "Missing ReplicationSource $ns/$app"
    continue
  fi
  patch=(-n "$ns" patch replicationsource "$app" --field-manager=dr-restore --type merge
    -p "{\"spec\":{\"paused\":false,\"trigger\":{\"manual\":\"post-recovery-$NOW\"}}}")
  if [[ ${DR_UNPAUSE_ALL:-0} != 1 ]]; then
    restored=$(kubectl -n "$ns" get pvc "$pvc" --ignore-not-found -o jsonpath='{.metadata.annotations.dr\.vdhinfra/restored}')
    if [[ -z $restored ]]; then
      warn "Leaving $ns/$app paused. After verification run DR_UNPAUSE_ALL=1 $0 to resume all."
      printf 'kubectl' >&2
      printf ' %q' "${patch[@]}" >&2
      printf '\n' >&2
      continue
    fi
  fi
  kubectl "${patch[@]}" >/dev/null
  echo "  triggered $ns/$app"
done

ok "backup triggers processed. Wait ~5 min then verify with cluster-health daily report."
