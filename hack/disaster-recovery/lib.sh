#!/usr/bin/env bash
# Shared helpers for the disaster recovery scripts.
# Source this file at the top of every script: source "$(dirname "$0")/lib.sh"

set -euo pipefail

# Color output
if [ -t 1 ]; then
  RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; BLUE='\033[0;34m'; NC='\033[0m'
else
  RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''
fi

log()    { echo -e "${BLUE}[DR $(date +%H:%M:%S)]${NC} $*" >&2; }
ok()     { echo -e "${GREEN}[DR $(date +%H:%M:%S)] ✓${NC} $*" >&2; }
warn()   { echo -e "${YELLOW}[DR $(date +%H:%M:%S)] !${NC} $*" >&2; }
err()    { echo -e "${RED}[DR $(date +%H:%M:%S)] ✗${NC} $*" >&2; }
fatal()  { err "$*"; exit 1; }

# Print intent + require y/N confirmation. Skipped if FORCE=1 in env.
confirm() {
  local prompt="${1:-Continue?}"
  if [ "${FORCE:-0}" = "1" ]; then
    warn "FORCE=1, skipping confirmation: $prompt"
    return 0
  fi
  read -r -p "$(echo -e "${YELLOW}>>>${NC} $prompt [y/N] ")" reply
  case "$reply" in
    y|Y|yes|YES) return 0 ;;
    *) fatal "Aborted by user" ;;
  esac
}

# Refuse to run against a healthy cluster (a workload still has running pods)
# unless FORCE=1.
require_workload_absent() {
  local ns="$1" sel="$2" what="$3"
  local n
  n=$(kubectl -n "$ns" get pod -l "$sel" -o name 2>/dev/null | wc -l | tr -d ' ')
  if [ "$n" -gt 0 ] && [ "${FORCE:-0}" != "1" ]; then
    fatal "$what is currently running ($n pod(s) match -n $ns -l $sel). \
This script is destructive and refuses to run against a healthy cluster. \
Set FORCE=1 to override (only do this if you're SURE you want to overwrite the current state)."
  fi
}

# Wait until a kubectl jsonpath query returns the expected value
wait_for() {
  local what="$1" cmd="$2" want="$3" timeout="${4:-300}"
  local start now actual
  start=$(date +%s)
  log "waiting for $what == '$want' (timeout ${timeout}s)..."
  while true; do
    actual=$(eval "$cmd" 2>/dev/null || echo "")
    if [ "$actual" = "$want" ]; then
      ok "$what is '$want'"
      return 0
    fi
    now=$(date +%s)
    if [ $((now - start)) -ge "$timeout" ]; then
      fatal "$what did not become '$want' within ${timeout}s (last value: '$actual')"
    fi
    sleep 5
  done
}

# Verify required tools are on PATH
require_tools() {
  local missing=()
  for t in "$@"; do
    command -v "$t" >/dev/null 2>&1 || missing+=("$t")
  done
  if [ ${#missing[@]} -gt 0 ]; then
    fatal "missing required tools: ${missing[*]}. Run 'mise install' from the repo root."
  fi
}

# Verify cluster is reachable
require_cluster() {
  if ! kubectl version --request-timeout=5s >/dev/null 2>&1; then
    fatal "cannot reach Kubernetes API. Check KUBECONFIG and try 'kubectl get nodes'."
  fi
}

# In restore order. Paths relative to kubernetes/main/apps.
# Plex is a hand-applied existing claim. Handle it like a plain PVC.
# manual: retained claims or shared state without one scalable workload. A dash means externally managed or unknown.
# namespace source claim kustomization path install workload size owner kind replicas
VOLSYNC_APPS=(
  "home-automation evcc evcc-data evcc home-automation/evcc/app home-automation/evcc/install.yaml evcc-web 1Gi helm deployment 1"
  "home-automation evcc-state evcc-state evcc home-automation/evcc/app home-automation/evcc/install.yaml evcc-web 64Mi helm deployment 1"
  "home-automation mosquitto mosquitto-data mosquitto home-automation/mosquitto/app home-automation/mosquitto/install.yaml mosquitto 1Gi helm deployment 1"
  "home-automation music-assistant music-assistant-data music-assistant home-automation/music-assistant/app home-automation/music-assistant/install.yaml music-assistant 10Gi helm deployment 1"
  "home-automation scrypted scrypted-config scrypted home-automation/scrypted/app home-automation/scrypted/install.yaml scrypted-web 5Gi helm deployment 1"
  "home-automation zwave-js-ui config-zwave-js-ui-0 zwave-js-ui home-automation/zwave-js-ui/app home-automation/zwave-js-ui/install.yaml zwave-js-ui 1Gi helm statefulset 1"
  "home-automation otbr data-otbr-0 otbr home-automation/otbr/app home-automation/otbr/install.yaml otbr 1Gi helm statefulset 1"
  "home-automation matter-server data-matter-server-0 matter-server home-automation/matter-server/app home-automation/matter-server/install.yaml matter-server 1Gi helm statefulset 1"
  "home-automation zigbee2mqtt zigbee2mqtt-config zigbee2mqtt home-automation/zigbee2mqtt/app home-automation/zigbee2mqtt/install.yaml zigbee2mqtt 2Gi helm deployment 1"
  "home-automation home-assistant home-assistant-config home-assistant home-automation/home-assistant/app home-automation/home-assistant/install.yaml home-assistant 75Gi helm deployment 1"
  "home-automation home-assistant-homedir home-assistant-homedir home-assistant home-automation/home-assistant/app home-automation/home-assistant/install.yaml home-assistant 10Gi helm deployment 1"
  "home-automation node-red-config node-red-config node-red-config home-automation/node-red-config/app home-automation/node-red-config/install.yaml - 5Gi manual - 0"
  "home-automation esphome esphome-config esphome home-automation/esphome/app home-automation/esphome/install.yaml esphome-web 1Gi helm deployment 1"
  "home-automation mealie mealie mealie home-automation/mealie/app home-automation/mealie/install.yaml mealie 15Gi helm deployment 1"
  "database influxdb-influxdb2 influxdb-influxdb2 influxdb-influxdb2 database/influxdb-influxdb2/app database/influxdb-influxdb2/install.yaml - 50Gi manual - 0"
  "database pgadmin pgadmin-config pgadmin database/pgadmin/app database/pgadmin/install.yaml pgadmin-web 5Gi helm deployment 1"
  "devtools forgejo forgejo-data forgejo devtools/forgejo/app devtools/forgejo/install.yaml forgejo 50Gi helm deployment 1"
  "dispatcharr dispatcharr dispatcharr-data dispatcharr dispatcharr/dispatcharr/app dispatcharr/dispatcharr/install.yaml dispatcharr-web 10Gi git deployment 1"
  "family-ai gezinsdienst gezinsdienst-data family-ai-gezinsdienst family-ai/gezinsdienst/app family-ai/gezinsdienst/install.yaml gezinsdienst 1Gi git deployment 1"
  "family-ai family-cloud-digest-state family-cloud-digest-state family-ai-cloud-backup family-ai/cloud-backup/app family-ai/cloud-backup/install.yaml - 1Gi manual - 0"
  "family-ai hermes-cloud-spend-shared hermes-cloud-spend-shared family-ai-cloud-backup family-ai/cloud-backup/app family-ai/cloud-backup/install.yaml - 1Gi manual - 0"
  "family-ai hermes-profiel-cloud-spend-3 hermes-profiel-cloud-spend-3 family-ai-cloud-backup family-ai/cloud-backup/app family-ai/cloud-backup/install.yaml - 1Gi manual - 0"
  "family-ai hermes-profiel-1 hermes-profiel-data-1 family-ai-hermes family-ai/hermes family-ai/hermes/install.yaml hermes-profiel-1 5Gi git deployment 1"
  "family-ai hermes-profiel-2 hermes-profiel-data-2 family-ai-hermes family-ai/hermes family-ai/hermes/install.yaml hermes-profiel-2 5Gi git deployment 1"
  "family-ai hermes-profiel-3 hermes-profiel-data-3 family-ai-hermes family-ai/hermes family-ai/hermes/install.yaml hermes-profiel-3 5Gi git deployment 1"
  "family-ai hermes-profiel-4 hermes-profiel-data-4 family-ai-hermes family-ai/hermes family-ai/hermes/install.yaml hermes-profiel-4 2Gi git deployment 1"
  "family-ai open-webui open-webui-data family-ai-open-webui family-ai/open-webui/app family-ai/open-webui/install.yaml open-webui 10Gi git deployment 1"
  "jellyfin jellyfin jellyfin-config jellyfin jellyfin/jellyfin/app jellyfin/jellyfin/install.yaml jellyfin-web 10Gi git deployment 1"
  "media calibre calibre-config calibre media/calibre/app media/calibre/install.yaml calibre-web 5Gi helm deployment 1"
  "media qbittorrent qbittorrent-config qbittorrent media/qbittorrent/app media/qbittorrent/install.yaml qbittorrent-web 5Gi helm deployment 1"
  "media plex plex plex media/plex/app media/plex/install.yaml plex 75Gi git deployment 1"
  "media radarr radarr-config radarr media/radarr/app media/radarr/install.yaml radarr-web 2Gi helm deployment 1"
  # tenant: the workload is applied from cluster-wires, so restore is by hand (hack/ops/keukenbord-restore-proof.sh shows the ReplicationDestination).
  "mypka keukenbord keukenbord-data mypka-keukenbord-backup mypka/boundary/keukenbord-backup mypka/boundary/install.yaml keukenbord 1Gi tenant deployment 1"
  "mypka ortho ortho-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka school school-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka tennis tennis-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka voetbal voetbal-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka travel-vdh travel-vdh-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka trip-autopilot trip-autopilot-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka flight-checkin flight-checkin-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka weerbutler weerbutler-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka teamregie teamregie-state mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 1Gi tenant - 0"
  "mypka mypka-runner mypka-runner-data mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 2Gi tenant - 0"
  "mypka print3d-work print3d-work mypka-tenant-backup mypka/boundary/tenant-backup mypka/boundary/install.yaml - 5Gi tenant - 0"
  "network headscale headscale-data headscale network/headscale/app network/headscale/install.yaml headscale 1Gi helm deployment 1"
  "ntfy ntfy ntfy ntfy ntfy/ntfy/app ntfy/ntfy/install.yaml ntfy 1Gi git deployment 1"
  "photos immich-db immich-pg-1 immich-db photos/immich-db/app photos/immich-db/install.yaml immich-pg 5Gi cnpg deployment 1"
  "vikunja vikunja vikunja-files vikunja vikunja/vikunja/app vikunja/vikunja/install.yaml vikunja 1Gi git deployment 1"
)

lookup_app() {
  local row
  for row in "${VOLSYNC_APPS[@]}"; do
    # shellcheck disable=SC2034 # Fields used by callers
    read -r ns app pvc ks dir install workload size owner kind replicas <<< "$row"
    if [[ $app == "$1" ]]; then
      # Inventory paths use the source name, even when the PVC has a different name.
      case "$ns/$app" in
        mypka/keukenbord) repo="volsync/$app" ;;
        mypka/*) repo="mypka-volsync/$app" ;;
        family-ai/*) repo="family-ai-volsync/$app" ;;
        devtools/forgejo) repo="forge-volsync/$app" ;;
        *) repo="volsync/$app" ;;
      esac
      secret="$app-volsync-secret"
      return
    fi
  done
  fatal "Expected a ReplicationSource name from lib.sh, got '$1'"
}

render_app() {
  local root url
  root="$(dirname "${BASH_SOURCE[0]}")/../../kubernetes/main/apps"
  rendered=$(flux build kustomization "$ks" --path "$root/$dir" \
    --kustomization-file "$root/$install" --dry-run)
  url=$(SECRET="$secret" yq -N '
    select(.kind == "ExternalSecret" and .spec.target.name == strenv(SECRET))
    | .spec.target.template.data.RESTIC_REPOSITORY' <<< "$rendered")
  [[ $url =~ ^s3:https?://[^/]+/"$repo"$ ]] || fatal "Expected repository $repo for $ns/$app"
  # shellcheck disable=SC2034 # Used by restore and snapshot listing
  restic=$(APP="$app" NS="$ns" PVC="$pvc" SECRET="$secret" yq -e -N -o=json -I=0 '
    select(.kind == "ReplicationSource" and .metadata.name == strenv(APP)
      and .metadata.namespace == strenv(NS) and .spec.sourcePVC == strenv(PVC))
    | .spec.restic | select(.moverSecurityContext.runAsUser != null and .repository == strenv(SECRET))
    | pick(["accessModes","cacheAccessModes","cacheCapacity","cacheStorageClassName",
        "storageClassName","volumeSnapshotClassName","moverSecurityContext",
        "moverPodLabels","moverResources","repository"])' <<< "$rendered") ||
    fatal "Missing or invalid ReplicationSource or mover UID for $ns/$app"
}

volsync_ks() {
  printf '%s\n' "${VOLSYNC_APPS[@]}" | awk '!seen[$4]++ {print $4}'
}

# Flux drops fields whose manager name starts with "kubectl". Anything that must
# survive a resume (pause, restored marker) is written under our own manager.
state_dir=${DR_STATE_DIR:-$HOME/.local/state/vdhinfra-dr}

save_state() {
  mkdir -p "$state_dir"
  printf '%s\n' "$2" > "$state_dir/$app.$1"
}

set_paused() {
  local source
  source=$(kubectl -n "$ns" get replicationsource "$app" --ignore-not-found -o name) || return 1
  if [[ -n $source ]]; then
    kubectl -n "$ns" patch replicationsource "$app" --field-manager=dr-restore --type merge -p "{\"spec\":{\"paused\":$1}}"
  fi
}

live_count() {
  kubectl -n "$ns" get "$kind" "$workload" --ignore-not-found -o jsonpath='{.spec.replicas}'
}

stop_workload() {
  local count
  count=$(live_count)
  if [[ ${count:-0} -gt 0 ]]; then
    save_state replicas "$count"
    kubectl -n "$ns" scale "$kind" "$workload" --replicas=0
  fi
}
