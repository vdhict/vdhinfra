#!/usr/bin/env bash
# Suspend all stateful Flux Kustomizations BEFORE Flux can apply them with
# empty data after a fresh bootstrap. Run this within seconds of `just main
# bootstrap` finishing.
#
# Idempotent: re-running on already-suspended KSes is a no-op.
source "$(dirname "$0")/lib.sh"
[[ ${DR_DRY_RUN:-0} != 1 ]] || exit 0
require_cluster
require_tools flux

log "suspending stateful Flux Kustomizations..."
for ks in postgres16 $(volsync_ks); do
  if kubectl -n flux-system get kustomization "$ks" >/dev/null 2>&1; then
    if [ "$(kubectl -n flux-system get kustomization "$ks" -o jsonpath='{.spec.suspend}')" = "true" ]; then
      log "  $ks already suspended"
    else
      flux suspend ks "$ks" 2>&1 | sed 's/^/    /'
    fi
  else
    warn "  $ks does not exist yet, Flux hasn't reconciled it. This is fine if bootstrap is still in progress."
  fi
done

# Pause after the suspend, so Flux cannot create or revert a source in between.
# Right after a bootstrap the VolSync CRD may not exist yet: warn, keep going.
log "pausing ReplicationSources..."
unpaused=0
for spec in "${VOLSYNC_APPS[@]}"; do
  read -r ns app _ <<< "$spec"
  set_paused true || unpaused=$((unpaused + 1))
done
if (( unpaused )); then
  warn "  $unpaused sources could not be read or paused: rerun this script once VolSync is installed."
fi

# Also scale workloads to 0 if they happen to already exist (covers the race
# where bootstrap was a few seconds ahead of this script).
log "scaling existing stateful workloads to 0 (in case they already started)..."
for spec in "${VOLSYNC_APPS[@]}"; do
  read -r ns app _ _ _ _ workload _ owner kind _ <<< "$spec"
  [[ $owner != cnpg && $owner != tenant ]] || continue
  stop_workload
done

# Postgres is special, CNPG manages its own pods via Cluster CR
if kubectl -n database get cluster postgres16 >/dev/null 2>&1; then
  warn "  database/cluster/postgres16 was already created, restore script will handle it"
fi

ok "stateful KSes suspended. You can now run 20-restore-postgres.sh + 30-restore-volsync-all.sh."
