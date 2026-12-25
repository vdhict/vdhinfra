#!/usr/bin/env bash
# chg-2026-11-22-010 (AGR-126: team, at night, >=2 days after release, canary + automatic rollback)
# HA pending updates WITHOUT the marketplace/HACS install path (route b of chg-2026-11-22-005).
#
#   usage: chg-2026-11-22-010-ha-updates.sh <batch> [--dry-run] [options]
#
#   b1      integrations evcc_intg, zonneplan_one, afvalbeheer, mass_queue, flightradar24, webrtc (one HA restart;
#           gate: HA automatic backup <26 h old, rollback: old dirs back + restart)
#   b2      cards apexcharts, button-card, timer-bar, kiosk-mode, mushroom, sonos-card, clock-weather (no restart)
#   b3      clock-weather-card v2.9.6 -> v3.1.0 + v3 config of its two cards (keuken, tsv) via WS lovelace/config/save
#           (live presses ONLY button.pixel_tablet_start_url_laden afterwards; --no-tablet-reload to skip)
#   b4      Shelly 2.1.1 stable on the 10 Shelly 1PM Mini Gen3, one at a time, stop on first failure
#   b5      Zigbee OTA of update.0xa4c138935509f13a ONLY (the two UPS-feed plugs are hard-refused)
#   skip    update.skip for the two UPS-feed plugs + the stale marketplace entries powercalc/flightradar24
#   remove  unused cards/integrations (AGR-131): delete resources, MOVE dirs to /config/.trash-<chg>/<run>/,
#           restart only if integrations moved. --defer-restart: leave the restart to a following `b1` run.
#           `remove --rollback <trash-run-dir>` puts a previous remove back.
#   pcremove  delete the 11 orphan powercalc config entries (22 entities, 0 statistics rows; list = keys of the
#           pinned export ~/homelab-exports/2026-11-22/powercalc-orphans-raw.json). RED-aborts on any drift;
#           live: VolumeSnapshot + .storage copy in pod + private local copy, REST delete one per 2 s, readback.
#
#   selftest  OFFLINE self-test of every guard (v6): no token read, no kubectl, no network, no evidence file.
#             All HA/pod/network helpers are replaced by stubs that abort if called.
#   --dry-run  every check, download, hash, stage-in-pod-/tmp, baseline, gate self-test and a browser canary that
#              serves the NEW frontend files to a headless browser only. No PVC write, no HA write, no restart.
#   FORCE_WINDOW=1  allow a live run outside 02:30-05:45 Europe/Amsterdam (b5: until 05:15).
#
# Rules this script keeps: no rm/unlink/find -delete (leftovers are moved/kept; cleanup is a later reviewed script);
# token only via process substitution / stdin (never argv, never printed); downloaded content is never executed,
# only hashed, parsed with python -I and copied; no family names in evidence (friendly names are never printed;
# screenshots + kiosk detail + lovelace JSON go to an out-of-repo dir); never press button.*_herstarten.
set -Eeuo pipefail
set -o noclobber

CHG="chg-2026-11-22-010"
# v6: absolute path of THIS file, resolved before any cd. v5 hashed "$SELF" after `cd "$REPO"`, so a relative
# invocation from another checkout printed the sha of the repo copy, not of the code that ran.
SELF="$(cd "$(dirname "$0")" && pwd -P)/$(basename "$0")"
NS=home-automation
DEPLOY=deploy/home-assistant
CTR=app
CC=/config/custom_components
WWW=/config/www/community
# v6 (Argus F3): the owner token only travels over verified TLS (envoy-internal), never plain HTTP to the LB IP.
HA_BASE="${HA_BASE:-https://hass.bluejungle.net}"
TOKEN_FILE="${HA_TOKEN_FILE:-$HOME/Code/homelab-migration/config/hasskey}"
REPO="$HOME/Code/homelab-migration/vdhinfra"
KV_DIR="$REPO/hack/kiosk-verify"
EVD="$REPO/ops/evidence/$CHG"
PRIV_ROOT="$HOME/Code/homelab-migration/backups/$CHG"     # out of repo: screenshots, lovelace JSON, kiosk detail
PVC_ROOT="/config/.$CHG"                                   # hidden: HA does not scan it
TRASH_ROOT="/config/.trash-$CHG"
GATE_SECONDS=600
ENT_GATE_SECONDS=900
HA_TARGET="2026.11"
HACS_LINE="2026.11"   # hacs.json minimum is checked against this; ha_preflight sets it to the running line
BACKUP_MAX_H=26
PVC_NAME=home-assistant-config
SNAP_CLASS=csi-ceph-blockpool
KIOSK_PERSONA=keuken-kiosk     # kantoor-kiosk LLAT entry is not a valid JWT (2026-11-22); the TSV dashboard is
                               # not admin-only, so it is rendered as the keuken kiosk user
TABLET_BUTTON=button.pixel_tablet_start_url_laden
TABLET_PAGE=sensor.pixel_tablet_huidige_pagina

# ---- pinned values, recorded 2026-11-22 ~14:00Z from the GitHub release API ------------------------------------
# B1  name|repo|tag|asset(or @tarball)|sha256 of asset/tarball|tag commit|component tree hash (files)|expected manifest version
B1_PINS=(
  "evcc_intg|marq24/ha-evcc|2026.12.4|evcc_intg.zip|e07f611d655687ce088429b9a8ece84056239a6abcc4240b5e6407a1b8a51f10|d229268b7204aba9940390a85fe43226b6087352|ef27004e3b8ea8cb623f4ed749e19267960fdab5218ed516bf439d0438293dc3 28|2026.12.4"
  "zonneplan_one|fsaris/home-assistant-zonneplan-one|2026.12.0|@tarball|8bd3d84a6ab7b073dcdb6a3daefde3c7848b2597d68300525759406999b16b35|b456c7af4d6611b40cbafd92cc949e24e3566de6|2fc55ae16685797ae1a0de9dda44a0fb69dfb26c70f9497fd63374582148afea 45|2026.12.0"
  "afvalbeheer|pippyn/Home-Assistant-Sensor-Afvalbeheer|v6.5.42|@tarball|52d8e000280f9055a3cbd63b4e5f6087022c672404cabed8b11798e6a5983d9b|118ec138293e2aecfdbd5c25a2cc6c5d30ae6da2|3becb74983b047138ffb328b56f4e692a4edef551139ab011ec840493061ee3e 49|6.5.42"
  "mass_queue|droans/mass_queue|1.0.0|@tarball|3a066b94f62cc4104edf73ad93092d4f18e71d8f01b1719b172eb7f8eb03e463|b391efc07065ccb41c7c46993f3567b814d9b321|7723f8ed67100914aa3c292ef58e3118bf160529a929cc57a84d50b61987caa7 26|1.0.0"
  "flightradar24|AlexandrErohin/home-assistant-flightradar24|v2.9.0|flightradar24.zip|1cbe765391d5afb3be3790cce0e81293cc5b5f80d06df339762bda1953c14b63|c47859a668055a190c3182237863fad77b7b3722|b759a9090d1522511c8c88327a336bc37e0c6db8b11b6b80b579ccef6c066d39 320|v2.9.0"
  "webrtc|AlexxIT/WebRTC|v3.7.1|@tarball|bd33f329fae3d7995d80080c66c2700077518b1d3342c25bc17f5ef0f06a78e8|e78a80594060018ef76073c7c75b9b42415b4d8f|9c5e8ba6bebf6f95e783ea40347575f3278e81d442507f0efc1e701735259c1f 16|v3.7.1"
)
# brief's registry sizes (informational; the gate uses the live baseline)
B1_REG_HINT="none for the 25-12 batch"
# Cards  dir|repo|tag|asset-set sha256 (sha256 of sorted 'sha256  name' lines of ALL release assets)|asset count|tag commit|main js|console banner regex|resource-url version token
B2_PINS=(
  "apexcharts-card|RomRider/apexcharts-card|v3.2.0|f562142f286f9b8837ff28cc0ddca874024aafcdfd9ac89b6457c7de731ba55a|1|42d0de7336ef2b7c62e74ab562d2fe692047c1bb|apexcharts-card.js||3.2.0"
  "button-card|custom-cards/button-card|v7.1.1|0f07e21cf7b35ef2475061682224b2d18cc09ce92d7535f8d116f973b5602bfa|1|d37e6fcb212ffe22deab7d09a82dd863e4a581ef|button-card.js||7.1.1"
  "timer-bar-card|rianadon/timer-bar-card|v1.32.0|911d657bb89c73d167a97402d78ea88b6b8066e27323e48ba76502cedea0c177|1|e4d08badeb5bac7f0321efee92471bbe5491985a|timer-bar-card.js||1.32.0"
  "kiosk-mode|NemesisRE/kiosk-mode|v16.1.0|a80bd4050065a7608a7f2d09a8e5b3870d4d32bbf6cf42fecc55a860fdfd3b29|2|32662479076ed31b17172aeb9e2f7d0f0dad780a|kiosk-mode.js|kiosk-mode[\\s\\S]{0,120}version v?16\\.1\\.0|16.1.0"
  "lovelace-mushroom|piitaya/lovelace-mushroom|v5.5.0|4b7195a1724c52eaaa6a882c334290acd6d3a7e9f9b5718bda7cf0ddbdafe5fa|2|6f8d558619137cfcc04ddcb34580704523969a06|mushroom.js|Mushroom[\\s\\S]{0,8}- v?5\\.5\\.0|5.5.0"
  "custom-sonos-card|punxaphil/custom-sonos-card|v10.19.0|22365d09455f796113779a8274feef842c3d54cb78789b875217f05836e9e337|1|0c094ce6b929e83b02baf9904c0670142898461e|custom-sonos-card.js||10.19.0"
  "clock-weather-card|pkissling/clock-weather-card|v3.2.1|9416f13d861f6fa6fb93936029210461b6088e2373e3700b884b15b3383c6eec|169|43659f59d18dfcd8065de6561f801a625af98be2|clock-weather-card.js|CLOCK-WEATHER-CARD[\\s\\S]{0,30}Version: v?3\\.2\\.1|3.2.1"
)
B3_PIN="clock-weather-card|pkissling/clock-weather-card|v3.1.0|331d12a0822496aac423d27d3f235753b3f023e3db9c5a0e145de6015503b493|169|88b50d8bdc8ecad68112d9318ba14ef9a7ea320e|clock-weather-card.js|CLOCK-WEATHER-CARD[\\s\\S]{0,30}Version: v?3\\.1\\.0|3.1.0"
B3_OLD_BANNER='CLOCK-WEATHER-CARD[\s\S]{0,30}Version: v?2\.9\.6'
# B3 card configs: v2 as found live on 2026-11-22 (must still match), v3 target (README v3.1.0 + v3.0.0 migration table)
B3_KEUKEN_V2='{"type":"custom:clock-weather-card","entity":"weather.forecast_thuis","sun_entity":"sun.sun","forecast_rows":3,"time_pattern":"HH:mm","time_format":24,"date_pattern":"ccc, d.MM.yy","hide_today_section":true,"hide_forecast_section":false,"show_humidity":false,"hide_clock":true,"hide_date":true,"hourly_forecast":false,"show_decimal":false}'
B3_KEUKEN_V3='{"type":"custom:clock-weather-card","entity":"weather.forecast_thuis","sun_entity":"sun.sun","sections":{"header":{"hide":true},"forecast_strip":{"hide":true},"forecast_list":{"count":3}}}'
B3_TSV_V2='{"type":"custom:clock-weather-card","entity":"weather.forecast_thuis","sun_entity":"sun.sun","forecast_rows":0,"time_pattern":"HH:mm","time_format":24,"date_pattern":"cccc dd LLLL yyyy","show_humidity":true}'
B3_TSV_V3='{"type":"custom:clock-weather-card","entity":"weather.forecast_thuis","sun_entity":"sun.sun","sections":{"header":{"rows":[{"segments":[{"type":"icon","icon":"mdi:thermometer"},{"type":"weather","attribute":"temperature"},{"type":"icon","icon":"mdi:water-percent"},{"type":"weather","attribute":"humidity"},{"type":"spacer"},{"type":"weather"}]},{"font_size":"4rem","alignment":"center","segments":[{"type":"time","time_pattern":"HH:mm"}]},{"alignment":"center","segments":[{"type":"icon","icon":"mdi:calendar"},{"type":"date","date_pattern":"cccc dd LLLL yyyy"}]}]},"forecast_strip":{"hide":true},"forecast_list":{"hide":true}}}'
# B4: canary first (shed light), then the Sonos relays
B4_ENTITIES=(update.verlichting_schuur_firmware update.sonos_play_1_firmware update.sonos_achtertuin_firmware
  update.sonos_surround_linksachter_firmware update.sonos_surround_rechtsachter_firmware update.sonos_sub_firmware
  update.sonos_eetkamer_firmware update.sonos_bartafel_firmware update.sonos_keuken_firmware update.sonos_arc_ultra_firmware)
# >>> B4 TARGET (v4, wq-091) - the ONE place to change it. Decision 24-11: 2.1.1.
#     2.2.1 (Shelly changelog: released 2026-11-13) passes the AGR-126 2-day rule, BUT on 24-11 HA offers 2.2.1 only to
#     the canary (already on 2.1.1); the other 9 are offered 2.1.1 (Shelly policy: older firmware gets the
#     intermediate 2.1.1 first), and 2.2.x on 1PM Mini Gen3 is a two-step repartition update. 2.2.1 = a later b4 run.
#     25-12: nine relays are on 2.1.1 and are offered 2.2.2 (released 22-12, AGR-126 2-day rule passed). The kitchen
#     relay is still on 2.0.0 (offered 2.1.1) and needs --skip update.sonos_keuken_firmware at this target.
B4_TARGET="2.2.2"
# <<< B4 TARGET
B4_WAIT=600 # 25-12: the 2.2.2 two-step update on the shed relay came back after about 300 s
B5_ENTITY=update.0xa4c138935509f13a; B5_TARGET="423114373"; B5_WAIT=2400
UPS_FEED=(update.0xa4c138909e11e8e9 update.0xa4c138bdc1d57e65)   # cluster/server UPS feed: NEVER install
SKIP_ENTITIES=(update.0xa4c138909e11e8e9 update.0xa4c138bdc1d57e65 update.powercalc_update update.flightradar24_update)
# REMOVE (AGR-131)
RM_CARDS=(config-template-card lovelace-navbar-card lovelace-expander-card weather-forecast-extended)
RM_CARD_PATTERN='config-template-card|navbar-card|expander-card|weather-forecast-extended|weatherforecastextended'
RM_INTEGRATIONS=(googlefindmy ms365_calendar scrypted)
# kiosk views + elements measured on 2026-11-22 as rendered there
VIEWS=("dashboard-keuken/keuken|mushroom-template-card,mushroom-chips-card,sonos-card,simple-tabs,clock-weather-card"
       "dashboard-keuken/schoolrooster|mushroom-chips-card"
       "dashboard-keuken/netwerk|mushroom-template-card,mushroom-chips-card"
       "dashboard-tsv/tsv_kantoor|bubble-card,mushroom-template-card,clock-weather-card")

# ---- args -----------------------------------------------------------------------------------------------------
BATCH="${1:-}"; [ $# -gt 0 ] && shift
DRY=0; DEFER_RESTART=0; TABLET_RELOAD=1; RM_ROLLBACK_DIR=""
B4_SKIP=()   # v5: --skip <update entity>, repeatable, b4 only; each must be a member of B4_ENTITIES
b4_member() { local x; for x in "${B4_ENTITIES[@]}"; do [ "$x" = "$1" ] && return 0; done; return 1; }
b4_skipped() { local x; for x in ${B4_SKIP[@]+"${B4_SKIP[@]}"}; do [ "$x" = "$1" ] && return 0; done; return 1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --defer-restart) DEFER_RESTART=1 ;;
    --no-tablet-reload) TABLET_RELOAD=0 ;;
    --skip) b4_member "${2:?--skip needs an update entity}" || { echo "FATAL: --skip $2 is not a member of B4_ENTITIES" >&2; exit 2; }
            B4_SKIP+=("$2"); shift ;;
    --rollback) RM_ROLLBACK_DIR="${2:?--rollback needs the trash run dir}"; shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
case "$BATCH" in b1|b2|b3|b4|b5|skip|remove|pcremove|selftest) ;; *) sed -n '2,29p' "$SELF" >&2; exit 2 ;; esac
# v6 (Argus F10): `remove --rollback <dir>` accepts ONLY a run dir directly under $TRASH_ROOT (string check here,
# symlink-resolved check in the pod in remove_rollback_dir). Defined before any side effect.
RB_DIR_RE='^/config/\.trash-chg-2026-11-22-010/[0-9]{8}T[0-9]{6}Z-[0-9]+$'
rollback_dir_ok() { [[ "$1" =~ $RB_DIR_RE ]]; }
if [ -n "$RM_ROLLBACK_DIR" ]; then
  [ "$BATCH" = remove ] || { echo "FATAL: --rollback is only valid with batch remove" >&2; exit 2; }
  rollback_dir_ok "$RM_ROLLBACK_DIR" || { echo "FATAL: --rollback dir must be /config/.trash-chg-2026-11-22-010/<run-ts>, got '$RM_ROLLBACK_DIR'" >&2; exit 2; }
fi

# ---- basics ---------------------------------------------------------------------------------------------------
ts()   { date -u +%Y%m%dT%H%M%SZ; }
log()  { echo "[$(date -u +%H:%M:%SZ)] $*"; }
die()  { echo "FATAL: $*" >&2; exit 1; }
KX()   { (cd "$REPO" && mise exec -- kubectl exec -n "$NS" "$DEPLOY" -c "$CTR" -- "$@"); }
KXI()  { (cd "$REPO" && mise exec -- kubectl exec -i -n "$NS" "$DEPLOY" -c "$CTR" -- "$@"); }
KC()   { (cd "$REPO" && mise exec -- kubectl "$@"); }
tok()  { cat "$TOKEN_FILE"; }
# token via process substitution (printf is a builtin: no argv exposure, no file on disk)
# v6 (F3): --proto =https refuses any non-TLS URL or redirect BEFORE the header is sent; curl verifies the cert
# (no -k/--insecure anywhere in this script; the selftest greps for it).
TLS_ONLY=(--proto "=https" --proto-redir "=https")
api()  { curl -fsS "${TLS_ONLY[@]}" -H @<(printf 'Authorization: Bearer %s\n' "$(tok)") -H "Content-Type: application/json" "$@"; }
case "$HA_BASE" in https://*) ;; *) echo "FATAL: HA_BASE must be https:// (owner token never over plain HTTP)" >&2; exit 2 ;; esac
sha()  { shasum -a 256 "$1" | cut -d' ' -f1; }

MAIN_PID=$$
RUN_TS="$(ts)-$$"
RUN_ID="$(echo "$RUN_TS" | tr 'A-Z' 'a-z')"
if [ "$BATCH" = selftest ]; then   # v6: offline, writes nothing outside a fresh mktemp dir, no evidence file
  DRY=1; MODE=selftest
  WORK="$(mktemp -d "${TMPDIR:-/tmp}/${CHG}-selftest.XXXXXX")"; PRIV="$WORK/priv"; PODRUN="/nonexistent"; EVF="(none)"
  ( umask 077; mkdir -p "$PRIV" )
  log "chg=$CHG batch=selftest (offline) bash=$BASH_VERSION scratch=$WORK"
  log "script sha256=$(sha "$SELF")"
else
cd "$REPO"
MODE=$([ "$DRY" = 1 ] && echo dry || echo live)
mkdir -p "$EVD"
n=$(ls "$EVD" | grep -c -E '^[0-9]{2}-' || true)
EVF="$EVD/$(printf '%02d' $((n + 1)))-$BATCH-$MODE-$RUN_TS.txt"
[ -e "$EVF" ] && die "evidence file exists: $EVF"
: > "$EVF"
exec >| >(tee -a "$EVF") 2>&1
PRIV="$PRIV_ROOT/$RUN_TS"; ( umask 077; mkdir -p "$PRIV" )
WORK="$(mktemp -d "${TMPDIR:-/tmp}/${CHG}.XXXXXX")"
[ -d "$WORK" ] && [ -z "$(ls -A "$WORK")" ] || die "scratch dir not fresh/empty"
PODRUN="$([ "$DRY" = 1 ] && echo "/tmp/$CHG-dry-$RUN_TS" || echo "$PVC_ROOT/$RUN_TS")"
log "chg=$CHG batch=$BATCH mode=$MODE run=$RUN_TS main_pid=$MAIN_PID bash=$BASH_VERSION"
log "evidence=$EVF private(out-of-repo)=$PRIV pod-work=$PODRUN scratch=$WORK"
log "script sha256=$(sha "$SELF")"
log "HA_BASE=$HA_BASE (TLS verified, --proto =https)"
fi

# ---- guards ---------------------------------------------------------------------------------------------------
window_guard() { # live only: 02:30-05:45 Europe/Amsterdam (b5 until 05:15); DSM window 01:15-02:25 stays clear
  [ "$DRY" = 1 ] && return 0
  local hm end=545; hm=$((10#$(TZ=Europe/Amsterdam date +%H%M)))
  [ "$BATCH" = b5 ] && end=515
  if [ "$hm" -ge 230 ] && [ "$hm" -lt "$end" ]; then log "window OK (local $(TZ=Europe/Amsterdam date +%H:%M))"; return 0; fi
  [ "${FORCE_WINDOW:-0}" = 1 ] && { log "window override FORCE_WINDOW=1 at local $(TZ=Europe/Amsterdam date +%H:%M)"; return 0; }
  die "outside the night window (local $(TZ=Europe/Amsterdam date +%H:%M); allowed 02:30-$(printf '%02d:%02d' $((end/100)) $((end%100)))); FORCE_WINDOW=1 to override"
}
# v6 (Argus F4): the UPS refusal is case-insensitive and bound to the IEEE address, not only to the entity-id string.
UPS_IEEE=(a4c138909e11e8e9 a4c138bdc1d57e65)   # z2m IEEE of the two UPS-feed plugs (= the hex in UPS_FEED)
B5_IEEE=a4c138935509f13a
lc() { printf '%s' "$1" | tr 'A-Z' 'a-z'; }
hexonly() { lc "$1" | sed -E 's/0x//g; s/[^0-9a-f]//g'; }   # 0xA4:C1-38_... / A4C1... -> a4c1...
ieee_hit() { # ieee_hit <any string> <ieee hex>: the IEEE in any common notation (0x, upper case, ':', '-', '_', ' ')
  local h; h="$(hexonly "$1")"; case "$h" in *"$2"*) return 0 ;; esac; return 1
}
is_ups() { # is_ups <entity or id string>: lower-case compare against UPS_FEED, or any UPS IEEE inside the string
  local e x; e="$(lc "$1")"
  for x in "${UPS_FEED[@]}"; do [ "$e" = "$(lc "$x")" ] && return 0; done
  for x in "${UPS_IEEE[@]}"; do ieee_hit "$e" "$x" && return 0; done
  return 1
}
ups_registry_hit() { # ups_registry_hit <entity>: registry binding - same device or IEEE in unique_id as a UPS feed
  local e; e="$(lc "$1")"
  reg_all | jq -e --arg e "$e" --argjson ups "$(printf '%s\n' "${UPS_FEED[@]}" | jq -R . | jq -s .)" '
    .result as $r
    | ([$r[] | select(.entity_id as $x | $ups | index($x)) | .device_id | select(. != null)]) as $udev
    | [$r[] | select((.entity_id|ascii_downcase) == $e)] as $me
    | ($me | length) > 0 and ($me[0].device_id as $d | ($d != null and ($udev | index($d)) != null))' >/dev/null && return 0
  reg_all | jq -r --arg e "$e" '.result[] | select((.entity_id|ascii_downcase) == $e) | "\(.unique_id // "")"' >| "$WORK/ups-uid.txt"
  local u x; u="$(cat "$WORK/ups-uid.txt")"
  for x in "${UPS_IEEE[@]}"; do ieee_hit "$u" "$x" && return 0; done
  return 1
}
# v6 (Argus F5): ONE guard for every write path - REST services (svc), the homeassistant.restart (restart_ha) and
# every WebSocket message (ws(): update.skip via call_service, lovelace config/resource writes).
guard_call() { # guard_call <domain> <service> <entity_id or ""> -> dies with REFUSED, returns 0 when allowed
  local d s e; d="$(lc "$1")"; s="$(lc "$2")"; e="$(lc "$3")"
  case "$e" in *herstart*) die "REFUSED: $3 is a restart button (never pressed)";; esac
  if [ "$d" = button ] && [ "$e" != "$TABLET_BUTTON" ]; then die "REFUSED: button $3 not allow-listed"; fi
  [ "$d" = button ] && [ "$BATCH" != b3 ] && die "REFUSED: button press outside b3"
  case "$d.$s" in
    update.install)
      is_ups "$e" && die "REFUSED: $3 feeds the cluster/server UPS - never install"
      case "$e" in *_beta_*) die "REFUSED: $3 is a beta channel";; esac
      case "$BATCH" in b4|b5) ;; *) die "REFUSED: update.install outside b4/b5";; esac
      [ "${GUARD_NO_REG:-0}" = 1 ] || ! ups_registry_hit "$e" || die "REFUSED: $3 is a UPS feed per registry (same device, or UPS IEEE in unique_id)" ;;
    update.skip)
      [ "$BATCH" = skip ] || die "REFUSED: update.skip outside the skip batch"
      local x ok=0; for x in "${SKIP_ENTITIES[@]}"; do [ "$e" = "$x" ] && ok=1; done
      [ "$ok" = 1 ] || die "REFUSED: update.skip on $3 is not in SKIP_ENTITIES" ;;
    homeassistant.restart)
      [ -z "$e" ] || die "REFUSED: homeassistant.restart with a target"
      case "$BATCH" in b1|remove) ;; *) die "REFUSED: homeassistant.restart outside b1/remove";; esac ;;
    switch.turn_on|switch.turn_off)
      case "$BATCH" in b4|b5) ;; *) die "REFUSED: switch write outside b4/b5";; esac
      case "$e" in switch.*) ;; *) die "REFUSED: $3 is not a switch";; esac
      is_ups "$e" && die "REFUSED: $3 is a UPS-feed switch" ;;
    button.press) ;;
    *) die "REFUSED: service $1.$2 is not on the allow-list" ;;
  esac
  return 0
}
LV_SAVE_OK=(dashboard-keuken dashboard-tsv)
WS_READ_TYPES=" lovelace/config lovelace/dashboards/list lovelace/resources config/entity_registry/list config_entries/get recorder/statistics_during_period "
ws_guard() { # ws_guard '<json array of messages>': every message must be a known read or an allowed write
  local i n m t
  jq -e 'type == "array"' <<<"$1" >/dev/null 2>&1 || die "REFUSED: WS payload is not a JSON array"
  n="$(jq 'length' <<<"$1")"
  i=0
  while [ "$i" -lt "$n" ]; do
    m="$(jq -c ".[$i]" <<<"$1")"; t="$(jq -r '.type // ""' <<<"$m")"
    case "$WS_READ_TYPES" in *" $t "*) i=$((i + 1)); continue ;; esac
    case "$t" in
      call_service)   # (dashboard configs may legitimately mention *_herstarten entities; only calls are checked)
        case "$(lc "$m")" in *herstart*) die "REFUSED: WS call names a restart button";; esac
        [ "$(jq -r '[.target.entity_id] | flatten | length' <<<"$m")" = 1 ] || die "REFUSED: WS call_service needs exactly one target entity"
        [ "$(jq -r '(.service_data // {}) | length' <<<"$m")" = 0 ] || die "REFUSED: WS call_service with service_data"
        guard_call "$(jq -r .domain <<<"$m")" "$(jq -r .service <<<"$m")" "$(jq -r '[.target.entity_id] | flatten | .[0]' <<<"$m")" ;;
      lovelace/config/save)
        [ "$BATCH" = b3 ] || die "REFUSED: lovelace config save outside b3"
        local u x ok=0; u="$(jq -r '.url_path // ""' <<<"$m")"
        for x in "${LV_SAVE_OK[@]}"; do [ "$u" = "$x" ] && ok=1; done
        [ "$ok" = 1 ] || die "REFUSED: lovelace config save on '$u' (allowed: ${LV_SAVE_OK[*]})" ;;
      lovelace/resources/update|lovelace/resources/create)
        case "$BATCH" in b2|b3|remove) ;; *) die "REFUSED: $t outside b2/b3/remove";; esac
        case "$(jq -r '.url // ""' <<<"$m")" in /local/community/*) ;; *) die "REFUSED: $t url outside /local/community/";; esac ;;
      lovelace/resources/delete)
        [ "$BATCH" = remove ] || die "REFUSED: $t outside remove" ;;
      *) die "REFUSED: WS message type '$t' is not on the allow-list" ;;
    esac
    i=$((i + 1))
  done
  return 0
}
svc() { # svc <domain> <service> <entity_id> [extra-json-fields]  -- every REST service call goes here (guard_call)
  local d="$1" s="$2" e="$3" extra="${4:-}"
  guard_call "$d" "$s" "$e"
  [ "$DRY" = 1 ] && { log "DRY: would call $d.$s on $e ${extra}"; return 0; }
  api -X POST --max-time "${SVC_TIMEOUT:-60}" -d "{\"entity_id\":\"$e\"${extra:+,$extra}}" "$HA_BASE/api/services/$d/$s" >/dev/null
}
for e in "${UPS_FEED[@]}"; do [ "$e" != "$B5_ENTITY" ] || die "B5 entity is a UPS feed"; done

# ---- WebSocket (token + messages via stdin into the pod; never argv) ----------------------------------------
WS_PY='
import json, sys, websocket
tok = sys.stdin.readline().strip()
msgs = json.loads(sys.stdin.read())
ws = websocket.create_connection("ws://localhost:8123/api/websocket", timeout=120); ws.recv()
ws.send(json.dumps({"type": "auth", "access_token": tok}))
if json.loads(ws.recv()).get("type") != "auth_ok":
    sys.exit("ws auth failed")
ok = True
for i, m in enumerate(msgs, 1):
    m = dict(m); m["id"] = i
    ws.send(json.dumps(m))
    while True:
        r = json.loads(ws.recv())
        if r.get("id") == i and r.get("type") == "result":
            print(json.dumps(r)); ok = ok and bool(r.get("success")); break
sys.exit(0 if ok else 4)
'
ws() { # ws '<json array of messages without id>'  -> one result JSON per line. v6: ws_guard runs first.
  ws_guard "$1"
  { printf '%s\n' "$(tok)"; printf '%s' "$1"; } | KXI python3 -I -c "$WS_PY"
}
ws1() { ws "[$1]" | head -1; }
ws_write() { # only for writes: refuses in dry-run (guard runs in dry-run too)
  ws_guard "$1"
  [ "$DRY" = 1 ] && { log "DRY: would send WS $(jq -c '[.[]|{type,domain,service,target}]' <<<"$1")" >&2; return 0; }
  ws "$1"
}

# ---- tree hash (same code locally and in the pod) ------------------------------------------------------------
TREEHASH_PY='
import hashlib, os, sys
root = sys.argv[1]
out = []
for dp, dn, fn in os.walk(root):
    dn[:] = [d for d in dn if d != "__pycache__"]
    for f in sorted(fn):
        p = os.path.join(dp, f)
        if os.path.islink(p):
            print("SYMLINK", p); sys.exit(3)
        h = hashlib.sha256(open(p, "rb").read()).hexdigest()
        out.append(h + "  " + os.path.relpath(p, root))
out.sort(key=lambda s: s.split("  ", 1)[1])
print(hashlib.sha256("\n".join(out).encode()).hexdigest(), len(out))
'
tree_local() { python3 -I -c "$TREEHASH_PY" "$1"; }
tree_pod()   { KX python3 -I -c "$TREEHASH_PY" "$1"; }

# ---- trap regime (as chg-005, bash 3.2: BASH_SUBSHELL guard, no BASHPID) --------------------------------------
ROLLBACK_FN=""; ROLLED=0; LIVE_OK=0; CHANGE_STARTED=0
on_err() {
  [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1
  set +e; trap - ERR
  log "ERR in main shell (line ${BASH_LINENO[0]:-?})"
  if [ "$CHANGE_STARTED" = 1 ] && [ "$ROLLED" = 0 ] && [ -n "$ROLLBACK_FN" ]; then ROLLED=1; "$ROLLBACK_FN"; fi
  log "RESULT $BATCH $MODE=FAIL"; exit 1
}
on_exit() {
  local rc=$?
  if [ "${BASH_SUBSHELL:-0}" = 0 ] && [ "$CHANGE_STARTED" = 1 ] && [ "$LIVE_OK" = 0 ] && [ "$ROLLED" = 0 ] && [ -n "$ROLLBACK_FN" ]; then
    set +e; ROLLED=1; "$ROLLBACK_FN"
  fi
  exit "$rc"
}
trap on_err ERR
trap on_exit EXIT
fail_and_rollback() { # explicit gate failure
  log "GATE FAIL: $*"
  set +e; trap - ERR
  if [ "$ROLLED" = 0 ] && [ -n "$ROLLBACK_FN" ]; then ROLLED=1; "$ROLLBACK_FN"; fi
  log "RESULT $BATCH $MODE=FAIL (rolled back: $ROLLED)"; exit 1
}

selftest_traps() { # dry-run: the poll body under the live trap regime must not reach the main-shell handler
  local saved; saved="$(trap -p ERR)"
  selftest_err() { [ "${BASH_SUBSHELL:-0}" = 0 ] || exit 1; log "SELFTEST: ERR reached the main shell"; exit 1; }
  trap selftest_err ERR
  local x; x="$(false; echo unreachable)" || true
  case "$x" in *SELFTEST*|*unreachable*) log "SELFTEST FAIL: subshell continued or ran the handler ('$x')"; exit 1 ;; esac
  log "SELFTEST forced subshell failure: handler exited the subshell only, main shell untouched"
  ST_HITS=0
  selftest_err() { if [ "${BASH_SUBSHELL:-0}" = 0 ]; then ST_HITS=$((ST_HITS + 1)); return 0; fi; exit 1; }
  set +e; { false; } | cat >/dev/null; ST_RC=$?; set -e
  log "SELFTEST forced pipeline-element failure: main-shell handler hits=$ST_HITS pipeline rc=$ST_RC"
  [ "$ST_HITS" = 1 ] || { log "SELFTEST FAIL: expected exactly 1 main-shell handler hit"; exit 1; }
  echo "x" >| "$WORK/noclobber-test"; echo "y" >| "$WORK/noclobber-test"
  log "SELFTEST >| rewrite under noclobber OK"
  eval "$saved"
}

# ---- HA state helpers --------------------------------------------------------------------------------------------
state_json() { api "$HA_BASE/api/states/$1"; }
st()   { state_json "$1" | jq -r .state; }
attr() { state_json "$1" | jq -r --arg a "$2" '.attributes[$a] // "null" | tostring'; }
ha_started() { st sensor.uptime; }
# The HA line a batch was reviewed for. The code batches (b1 and up) stay pinned to HA_TARGET; b4 only installs Shelly/Sonos
# device firmware through update.install and does not depend on the HA line, so it also runs on 2026.12.x
# (night 21-12 stopped here after the core update of 12-12).
ha_line_ok() { # ha_line_ok <batch> <ha version>
  case "$2" in "$HA_TARGET".*) return 0 ;; 2026.12.*) case "$1" in b1|b2|b4) return 0 ;; *) return 1 ;; esac ;; *) return 1 ;; esac
}
ha_preflight() {
  local cfg ver state
  cfg="$(api "$HA_BASE/api/config")"; ver="$(jq -r .version <<<"$cfg")"; state="$(jq -r .state <<<"$cfg")"
  log "HA version $ver state $state"
  HACS_LINE="${ver%.*}"
  ha_line_ok "$BATCH" "$ver" || die "HA is $ver, not a line batch $BATCH was reviewed for ($HA_TARGET.x)"
  [ "$state" = RUNNING ] || die "HA not RUNNING"
}
restart_guard() { # no restart while a backup runs or within 15 min of the next scheduled automatic backup
  local bs nxt now_e nxt_e
  bs="$(st sensor.backup_backup_manager_state)"; nxt="$(st sensor.backup_next_scheduled_automatic_backup)"
  log "backup manager state=$bs next automatic backup=$nxt"
  [ "$bs" = idle ] || die "backup manager not idle ($bs) - wait and rerun"
  now_e=$(date -u +%s)
  nxt_e=$(python3 -I -c 'import sys,datetime;print(int(datetime.datetime.fromisoformat(sys.argv[1]).timestamp()))' "$nxt" 2>/dev/null || echo 0)
  if [ "$nxt_e" -gt 0 ] && [ $((nxt_e - now_e)) -gt -300 ] && [ $((nxt_e - now_e)) -lt 900 ]; then
    die "automatic backup due within 15 min ($nxt) - wait until it has finished"
  fi
}
gate_running() { # /api/config 200 + state RUNNING, 10-min give-up
  local t0=$SECONDS code state
  while [ $((SECONDS - t0)) -lt $GATE_SECONDS ]; do
    code="$(curl -s "${TLS_ONLY[@]}" -o "$WORK/cfg.json" -w '%{http_code}' -H @<(printf 'Authorization: Bearer %s\n' "$(tok)") "$HA_BASE/api/config" || true)"
    if [ "$code" = 200 ]; then
      state="$(jq -r .state "$WORK/cfg.json" 2>/dev/null || true)"
      [ "$state" = RUNNING ] && { log "gate RUNNING after $((SECONDS - t0))s"; return 0; }
    fi
    sleep 5
  done
  log "gate RUNNING FAILED after ${GATE_SECONDS}s (last http=${code:-none})"; return 1
}
RESTART_ISSUED=0
restart_ha() { # returns non-zero if HA did not actually restart (sensor.uptime start stamp unchanged)
  local before after t0=$SECONDS
  guard_call homeassistant restart ""   # v6 (F5): before any HA call
  before="$(ha_started 2>/dev/null || echo unknown)"
  RESTART_ISSUED=1
  api -X POST --max-time 30 -d '{}' "$HA_BASE/api/services/homeassistant/restart" >/dev/null || log "restart POST returned an error (checking start stamp anyway)"
  sleep 20
  while [ $((SECONDS - t0)) -lt $GATE_SECONDS ]; do
    after="$(ha_started 2>/dev/null || echo "")"
    if [ -n "$after" ] && [ "$after" != unknown ] && [ "$after" != unavailable ] && [ "$after" != "$before" ]; then
      log "HA restarted: start stamp $before -> $after"; return 0
    fi
    sleep 5
  done
  log "HA did NOT restart (start stamp still $before)"; return 1
}
check_config() { api -X POST --max-time 120 -d '{}' "$HA_BASE/api/config/core/check_config" | jq -r .result; }
err_count() { # err_count <regex>: ERROR lines in the current HA log matching regex (case-insensitive); counts only
  api "$HA_BASE/api/error_log" | grep -E ' ERROR ' | grep -c -i -E "$1" || true
}
err_total() { api "$HA_BASE/api/error_log" | grep -c -E ' ERROR ' || true; }
err_by_logger() { api "$HA_BASE/api/error_log" | grep -E ' ERROR ' | grep -i -E "$1" \
  | sed -E 's/^[^[]*\[([^]]*)\].*/\1/' | sort | uniq -c | sort -rn | head -8 || true; }

STORAGE_PY='
import json, os
d = "/config/.storage"
for f in sorted(os.listdir(d)):
    p = os.path.join(d, f)
    if not os.path.isfile(p): continue
    try:
        j = json.load(open(p))
        print(f, j.get("version"), j.get("minor_version"))
    except Exception:
        print(f, "n/a", "n/a")
'
storage_versions() { KX python3 -I -c "$STORAGE_PY"; }
ENTRYV_PY='
import json, sys
doms = set(sys.argv[1].split(","))
d = json.load(open("/config/.storage/core.config_entries"))
for e in sorted(d["data"]["entries"], key=lambda e: e["entry_id"]):
    if e.get("domain") in doms:
        print(e["domain"], e["entry_id"][:8], e.get("version"), e.get("minor_version"))
'
entry_versions() { KX python3 -I -c "$ENTRYV_PY" "$1"; }
storage_moved() { # storage_moved <before> <after> -> prints moved files (version changed on an existing file)
  awk 'NR==FNR{v[$1]=$2" "$3; next} ($1 in v) && v[$1] != $2" "$3 {print $1": "v[$1]" -> "$2" "$3}' "$1" "$2"
}

snapshot() { # VolumeSnapshot of the HA config PVC (dry-run: server-side dry run)
  local name="ha-config-pre-chg010-$BATCH-$(echo "$RUN_TS" | cut -d- -f1 | tr 'A-Z' 'a-z')"
  local y="apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: $name
  namespace: $NS
  labels: {change: $CHG}
spec:
  volumeSnapshotClassName: $SNAP_CLASS
  source:
    persistentVolumeClaimName: $PVC_NAME"
  if [ "$DRY" = 1 ]; then
    printf '%s\n' "$y" | KC apply --dry-run=server -f - | sed 's/^/[snapshot dry-run] /'
    SNAP="$name(dry-run)"; return 0
  fi
  printf '%s\n' "$y" | KC apply -f - | sed 's/^/[snapshot] /'
  local t0=$SECONDS r
  while [ $((SECONDS - t0)) -lt 300 ]; do
    r="$(KC -n "$NS" get volumesnapshot "$name" -o jsonpath='{.status.readyToUse}' 2>/dev/null || true)"
    [ "$r" = true ] && { log "snapshot $name readyToUse=true"; SNAP="$name"; return 0; }
    sleep 5
  done
  die "snapshot $name not ready after 300s"
}
print_snapshot_restore() {
  cat <<EOF
==== SNAPSHOT RESTORE (manual, owner of the night run) - a .storage / config-entry version moved ====
Image-only/code-only rollback is unsafe now (runbook home-assistant-upgrade.md). Restore from snapshot $SNAP:
  cd $REPO && eval "\$(mise env -s bash)"
  flux -n $NS suspend helmrelease home-assistant
  kubectl -n $NS scale $DEPLOY --replicas=0
  # 1. clone the snapshot into a NEW claim (the live PVC stays untouched until step 3)
  kubectl apply -f - <<YAML
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: ha-config-restore-$RUN_ID, namespace: $NS}
spec:
  storageClassName: rook-ceph-block
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: 75Gi}}
  dataSource: {apiGroup: snapshot.storage.k8s.io, kind: VolumeSnapshot, name: $SNAP}
YAML
  # 2. debug pod mounting both claims (restore at /restore, live at /config); then inside it:
  #      cp -a /restore/.storage/. /config/.storage/   and   cp -a /restore/custom_components/<dir> /config/custom_components/
  #    (move the current dirs aside first with mv - never rm)
  # 3. kubectl -n $NS scale $DEPLOY --replicas=1 ; flux -n $NS resume helmrelease home-assistant
  # 4. gate: /api/config 200 + RUNNING, config entries loaded, check_config valid
EOF
}

backup_fresh() { # backup_fresh <ISO time of the last successful backup> <now epoch> -> 0 when 0..BACKUP_MAX_H hours old
  python3 -I -c 'import sys,datetime
try: t=datetime.datetime.fromisoformat(sys.argv[1]).timestamp()
except ValueError: sys.exit(1)
sys.exit(0 if 0 <= int(sys.argv[2])-t <= int(sys.argv[3])*3600 else 1)' "$1" "$2" "$BACKUP_MAX_H"
}
ha_backup_gate() { # b1: HA's own automatic backup is the whole-system way back (unattended runs may not make a VolumeSnapshot)
  local last; last="$(st sensor.backup_last_successful_automatic_backup)"
  backup_fresh "$last" "$(date -u +%s)" || die "last successful automatic backup '$last' is older than ${BACKUP_MAX_H}h or unreadable"
  local f; f="$(KX find /config/backups -maxdepth 1 -name '*.tar' -mmin "-$((BACKUP_MAX_H * 60))" | sort | tail -1)"
  [ -n "$f" ] || die "no backup file younger than ${BACKUP_MAX_H}h in /config/backups - make one in HA first"
  SNAP="$f"; log "backup gate OK: last successful automatic backup $last, local file $f"
}
print_backup_restore() {
  cat <<EOF
==== HA BACKUP RESTORE (manual) - a .storage / config-entry version moved, or HA did not come back ====
  Backup file in the config volume: $SNAP   Old component dirs: $PODRUN/old and $PODRUN/precopy.
  A. HA UI reachable: Settings > System > Backups > that backup > Restore > configuration only (needs the backup key).
  B. HA UI not reachable (the pod still takes exec): in $NS $DEPLOY, container $CTR, for each swapped dir
       mv /config/custom_components/<name> $PODRUN/failed/<name> ; mv $PODRUN/old/<name> /config/custom_components/<name>
     and for .storage unpack homeassistant.tar.gz from the backup file (encrypted: needs the backup key), then restart the pod.
  gate: /api/config 200 + RUNNING, config entries loaded, check_config valid
EOF
}

# ---- download + verify ---------------------------------------------------------------------------------------
tag_commit() { # deref lightweight or annotated tag to a commit sha
  local repo="$1" tag="$2" t s
  t="$(gh api "repos/$repo/git/ref/tags/$tag" --jq '.object.type')"; s="$(gh api "repos/$repo/git/ref/tags/$tag" --jq '.object.sha')"
  if [ "$t" = tag ]; then s="$(gh api "repos/$repo/git/tags/$s" --jq '.object.sha')"; fi
  echo "$s"
}
release_check() { # release_check repo tag -> dies on prerelease/draft or <2 days old
  local repo="$1" tag="$2" j pub age
  j="$(gh api "repos/$repo/releases/tags/$tag")"
  [ "$(jq -r .prerelease <<<"$j")" = false ] || die "$repo $tag is a prerelease"
  [ "$(jq -r .draft <<<"$j")" = false ] || die "$repo $tag is a draft"
  pub="$(jq -r .published_at <<<"$j")"
  age=$(( ($(date -u +%s) - $(python3 -I -c 'import sys,datetime;print(int(datetime.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00")).timestamp()))' "$pub")) / 86400 ))
  [ "$age" -ge 2 ] || die "$repo $tag published $pub (<2 days, AGR-126)"
  log "[$repo] $tag published $pub ($age d old), not prerelease/draft"
}
EXTRACT_PY='
import os, sys, tarfile, zipfile
src, dest, sub = sys.argv[1:4]
dest = os.path.realpath(dest); os.makedirs(dest)
def safe(rel):
    if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
        sys.exit("path traversal guard: " + rel)
    t = os.path.realpath(os.path.join(dest, rel))
    if not t.startswith(dest + os.sep): sys.exit("escapes dest: " + rel)
    return t
n = 0
if src.endswith(".zip"):
    z = zipfile.ZipFile(src)
    for i in z.infolist():
        if (i.external_attr >> 16) & 0o170000 == 0o120000: sys.exit("symlink entry refused: " + i.filename)
        if i.is_dir(): continue
        t = safe(i.filename); os.makedirs(os.path.dirname(t), exist_ok=True)
        with open(t, "xb") as fh: fh.write(z.read(i))
        n += 1
else:
    tf = tarfile.open(src)
    for m in tf.getmembers():
        rel = m.name.split("/", 1)[1] if "/" in m.name else ""
        if not rel.startswith(sub + "/"): continue
        if m.issym() or m.islnk(): sys.exit("link entry refused: " + m.name)
        if not m.isfile(): continue
        t = safe(rel[len(sub) + 1:]); os.makedirs(os.path.dirname(t), exist_ok=True)
        with open(t, "xb") as fh: fh.write(tf.extractfile(m).read())
        n += 1
print("extracted", n, "files")
'
MANIFEST_PY='
import json, sys
m = json.load(open(sys.argv[1]))
if m.get("domain") != sys.argv[2]: sys.exit("manifest domain %r != %r" % (m.get("domain"), sys.argv[2]))
if m.get("version") != sys.argv[3]: sys.exit("manifest version %r != %r" % (m.get("version"), sys.argv[3]))
print("manifest domain=%s version=%s requirements=%s dependencies=%s" % (m["domain"], m["version"], m.get("requirements"), m.get("dependencies")))
'
HACSMIN_PY='
import json, sys
v = json.load(open(sys.argv[1])).get("homeassistant", "0")
need = tuple(int(x) for x in v.split(".")[:2]); tgt = tuple(int(x) for x in sys.argv[2].split("."))
print("hacs.json homeassistant min", v, "running", sys.argv[2]); sys.exit(0 if need <= tgt else 1)
'
fetch_integration() { # pin line -> $WORK/b1/<name>/x (verified)
  local NAME REPOSLUG TAG ASSET SHA COMMIT TREE VER D got c
  IFS='|' read -r NAME REPOSLUG TAG ASSET SHA COMMIT TREE VER <<<"$1"
  D="$WORK/b1/$NAME"; mkdir -p "$D/dl"
  release_check "$REPOSLUG" "$TAG"
  c="$(tag_commit "$REPOSLUG" "$TAG")"; [ "$c" = "$COMMIT" ] || die "[$NAME] tag $TAG -> $c, pinned $COMMIT"
  if [ "$ASSET" = "@tarball" ]; then
    gh api "repos/$REPOSLUG/tarball/$TAG" >| "$D/dl/src.tar.gz"
    got="$(sha "$D/dl/src.tar.gz")"
    if [ "$got" = "$SHA" ]; then log "[$NAME] tarball sha256 OK $got"
    else log "[$NAME] WARN tarball sha256 $got != pinned $SHA (GitHub archive bytes are not guaranteed stable); the component tree hash below is the binding check"; fi
    python3 -I -c "$EXTRACT_PY" "$D/dl/src.tar.gz" "$D/x" "custom_components/$NAME" | sed "s/^/[$NAME] /"
  else
    gh release download "$TAG" -R "$REPOSLUG" -p "$ASSET" -D "$D/dl" >/dev/null
    got="$(sha "$D/dl/$ASSET")"; [ "$got" = "$SHA" ] || die "[$NAME] sha256 $got != pinned $SHA"
    [ "$(gh api "repos/$REPOSLUG/releases/tags/$TAG" --jq ".assets[]|select(.name==\"$ASSET\")|.digest")" = "sha256:$SHA" ] || die "[$NAME] GitHub digest != pin"
    log "[$NAME] asset sha256 + GitHub digest OK $got"
    python3 -I -c "$EXTRACT_PY" "$D/dl/$ASSET" "$D/x" "." | sed "s/^/[$NAME] /"
  fi
  [ "$(tree_local "$D/x")" = "$TREE" ] || die "[$NAME] component tree $(tree_local "$D/x") != pinned $TREE"
  log "[$NAME] component tree hash OK ($TREE files)"
  python3 -I -c "$MANIFEST_PY" "$D/x/manifest.json" "$NAME" "$VER" | sed "s/^/[$NAME] /"
  if gh api "repos/$REPOSLUG/contents/hacs.json?ref=$TAG" --jq .content 2>/dev/null | base64 -d >| "$D/hacs.json" 2>/dev/null && [ -s "$D/hacs.json" ]; then
    python3 -I -c "$HACSMIN_PY" "$D/hacs.json" "$HACS_LINE" | sed "s/^/[$NAME] /" || die "[$NAME] needs newer HA"
  fi
}
fetch_cardset() { # pin line -> $WORK/cards/<dir>/x (assets + .js.gz, verified)
  local DIR REPOSLUG TAG SETSHA CNT COMMIT MAINJS BANNER VTOK D c got f
  IFS='|' read -r DIR REPOSLUG TAG SETSHA CNT COMMIT MAINJS BANNER VTOK <<<"$1"
  D="$WORK/cards/$DIR"; mkdir -p "$D/dl" "$D/x"
  release_check "$REPOSLUG" "$TAG"
  c="$(tag_commit "$REPOSLUG" "$TAG")"; [ "$c" = "$COMMIT" ] || die "[$DIR] tag $TAG -> $c, pinned $COMMIT"
  (cd "$D/dl" && gh release download "$TAG" -R "$REPOSLUG" >/dev/null)
  (cd "$D/dl" && shasum -a 256 * | sort -k2) >| "$D/assets.sha"
  gh api "repos/$REPOSLUG/releases/tags/$TAG" --jq '.assets[]|"\(.digest|sub("sha256:";""))  \(.name)"' | sort -k2 >| "$D/api.sha"
  cmp -s "$D/assets.sha" "$D/api.sha" || die "[$DIR] local asset hashes != GitHub digests"
  got="$(shasum -a 256 < "$D/assets.sha" | cut -d' ' -f1)"
  [ "$got" = "$SETSHA" ] || die "[$DIR] asset-set sha256 $got != pinned $SETSHA"
  [ "$(wc -l < "$D/assets.sha" | tr -d ' ')" = "$CNT" ] || die "[$DIR] asset count != $CNT"
  [ -f "$D/dl/$MAINJS" ] || die "[$DIR] main js $MAINJS missing in release"
  log "[$DIR] $TAG $CNT assets, asset-set sha256 OK $got, GitHub digests match"
  cp -p "$D/dl/"* "$D/x/"
  for f in "$D/x/"*.js; do gzip -9 -n -c "$f" >| "$f.gz"; done   # HA serves the .gz sidecar to gzip clients
  sha "$D/x/$MAINJS" >| "$D/mainjs.sha"
  read -r TH TN <<<"$(tree_local "$D/x")"; echo "$TH $TN" >| "$D/treehash"
  log "[$DIR] staged tree (assets + .js.gz) $TH ($TN files)"
}

# ---- pod staging / pre-copy ----------------------------------------------------------------------------------
push_dir() { # push_dir <local dir> <pod dir> : copy + verify by tree hash
  KX mkdir -p "$2"
  (cd "$1" && COPYFILE_DISABLE=1 tar -cf - .) | KXI tar -C "$2" --no-same-owner -xf -
  local want have; want="$(tree_local "$1")"; have="$(tree_pod "$2")"
  [ "$want" = "$have" ] || die "staged $2 differs ($want vs $have)"
  log "staged + verified $2 ($have)"
}
precopy() { # precopy <live dir> <name> : cp -a to $PODRUN/precopy/<name> and verify
  KX mkdir -p "$PODRUN/precopy"
  KX cp -a "$1" "$PODRUN/precopy/$2"
  local a b; a="$(tree_pod "$1")"; b="$(tree_pod "$PODRUN/precopy/$2")"
  [ "$a" = "$b" ] || die "pre-copy of $1 differs"
  log "pre-copy $1 -> $PODRUN/precopy/$2 verified ($a)"
  echo "$a" >| "$WORK/pre-$2.tree"
}

# ---- kiosk verification ---------------------------------------------------------------------------------------
KV_LAST=""
kv() { # kv <tag> <view-url-path> [kiosk-verify args...] -> 0 PASS; filtered lines to evidence, full output private
  local tag="$1" view="$2"; shift 2
  local out="$PRIV/kv-$tag-$(echo "$view" | tr / _).txt" shot="$PRIV/kv-$tag-$(echo "$view" | tr / _).png" rc=1 try
  for try in 1 2; do
    (cd "$KV_DIR" && mise exec -- uv run kiosk-verify "https://hass.bluejungle.net/$view" --as="$KIOSK_PERSONA" \
       --wait=10000 --screenshot="$shot" "$@") >| "$out" 2>&1 && rc=0 || rc=1
    [ "$rc" = 0 ] && break
    grep -q -E 'auth redirect|hui-root\)' "$out" && grep -q -E 'dashboard rendered.*FAIL' "$out" || break
    log "kiosk [$tag] $view: not rendered on try $try (transient login redirect seen 2026-11-22), retrying once"
  done
  grep -E '^\s+(console /|dashboard rendered|error/warning|console custom|element |render-card)|^result:|^selftest:' "$out" \
    | sed -E "s/serving .* from local dir/serving local dir/; s|^|[kiosk $tag $view] |" || true
  log "[kiosk $tag $view] screenshot sha256 $(sha "$shot" 2>/dev/null || echo none) (private: $shot)"
  KV_LAST="$out"; return $rc
}
view_elements_args() { local e out=""; IFS=',' read -r -a _els <<<"$1"; for e in "${_els[@]}"; do out="$out --expect-element=$e"; done; echo "$out"; }

# ---- lovelace helpers --------------------------------------------------------------------------------------------
resources() { ws1 '{"type":"lovelace/resources"}' | jq -c '.result'; }
reg_all() { # entity registry, fetched once per run (b4/b5/skip/remove)
  [ -s "$WORK/reg-all.json" ] || ws1 '{"type":"config/entity_registry/list"}' >| "$WORK/reg-all.json"
  cat "$WORK/reg-all.json"
}
res_for() { # res_for <community dir> -> the single resource JSON whose URL is under /local/community/<dir>/
  local r n; r="$(resources | jq -c --arg p "/local/community/$1/" '[.[]|select(.url|startswith($p))]')"
  n="$(jq length <<<"$r")"; [ "$n" = 1 ] || die "expected exactly 1 lovelace resource under /local/community/$1/, found $n"
  jq -c '.[0]' <<<"$r"
}
url_bytes_check() { # url_bytes_check <url-path?query> <expected sha256> : plain + gzip both serve the expected bytes
  local u="$1" want="$2" h1 h2 enc
  curl -fsS -o "$WORK/u.plain" "$HA_BASE$u"; h1="$(sha "$WORK/u.plain")"
  enc="$(curl -fsS -D - -o "$WORK/u.gz" -H 'Accept-Encoding: gzip' "$HA_BASE$u" | tr -d '\r' | awk -F': ' 'tolower($1)=="content-encoding"{print $2}')"
  if [ "$enc" = gzip ]; then h2="$(gzip -dc < "$WORK/u.gz" | shasum -a 256 | cut -d' ' -f1)"; else h2="$(sha "$WORK/u.gz")"; fi
  log "GET $u plain=${h1:0:16} gzip(${enc:-none})=${h2:0:16} want=${want:0:16}"
  [ "$h1" = "$want" ] && [ "$h2" = "$want" ]
}

# ================================================================================================================
# B1 integrations
# ================================================================================================================
B1_DOMS="evcc_intg,zonneplan_one,afvalbeheer,mass_queue,flightradar24,webrtc"
b1_entity_counts() { # one line per domain: dom registry available ; and loaded entry ids
  ws1 '{"type":"config/entity_registry/list"}' | jq -c --arg d "$B1_DOMS" '[.result[]|select(.platform as $p|($d|split(","))|index($p))|{e:.entity_id,p:.platform}]' >| "$WORK/reg.json"
  api "$HA_BASE/api/states" | jq -r --slurpfile r "$WORK/reg.json" --arg d "$B1_DOMS" '
    (reduce .[] as $s ({}; .[$s.entity_id]=$s.state)) as $m
    | ($d|split(","))[] as $dom
    | [$r[0][]|select(.p==$dom)] as $x
    | "\($dom) \($x|length) \([$x[]|select($m[.e]!=null and $m[.e]!="unavailable")]|length)"'
}
b1_entries() { ws1 '{"type":"config_entries/get"}' | jq -r --arg d "$B1_DOMS" '.result[]|select(.domain as $x|($d|split(","))|index($x))|"\(.domain) \(.entry_id[0:8]) \(.state)"' | sort; }
b1_eval() { # b1_eval <base counts file> <now counts file> <base entries> <now entries> -> 0 pass; prints verdict lines
  local ok=0 dom r0 a0 r1 a1 tol
  while read -r dom r0 a0; do
    read -r _ r1 a1 <<<"$(grep "^$dom " "$2" || echo "$dom 0 0")"
    tol=$(( (a0 * 5 + 99) / 100 )); [ "$a0" -gt 0 ] && [ "$tol" -lt 1 ] && tol=1
    if [ "$r1" -ge "$r0" ] && [ "$a1" -ge $((a0 - tol)) ]; then echo "  $dom registry $r0->$r1 available $a0->$a1 (tolerance -$tol) OK"
    else echo "  $dom registry $r0->$r1 available $a0->$a1 (tolerance -$tol) FAIL"; ok=1; fi
  done < "$1"
  local missing; missing="$(awk '$3=="loaded"{print $1" "$2}' "$3" | while read -r d i; do grep -q "^$d $i loaded$" "$4" || echo "$d:$i"; done)"
  if [ -n "$missing" ]; then echo "  entries no longer loaded: $missing"; ok=1; else echo "  all baseline-loaded entries loaded"; fi
  return $ok
}
b1_rollback() {
  log "ROLLBACK b1: storage/entry version check first"
  storage_versions >| "$WORK/storage.after" 2>/dev/null || true
  entry_versions "$B1_DOMS" >| "$WORK/entryv.after" 2>/dev/null || true
  local moved; moved="$(storage_moved "$WORK/storage.before" "$WORK/storage.after")"
  if [ -n "$moved" ] || ! cmp -s "$WORK/entryv.before" "$WORK/entryv.after"; then
    log "ROLLBACK b1 STOPPED: versions moved - code rollback would leave newer data for older code"
    [ -n "$moved" ] && echo "$moved" | sed 's/^/  .storage moved: /'
    diff "$WORK/entryv.before" "$WORK/entryv.after" | sed 's/^/  entry versions: /' || true
    print_backup_restore; log "RESULT b1 live=FAIL needs-backup-restore"; exit 1
  fi
  local n
  for n in $B1_SWAPPED; do
    KX mkdir -p "$PODRUN/failed"
    if KX test -e "$CC/$n"; then KX mv "$CC/$n" "$PODRUN/failed/$n"; fi
    KX mv "$PODRUN/old/$n" "$CC/$n"
    [ "$(tree_pod "$CC/$n")" = "$(cat "$WORK/pre-$n.tree")" ] || { log "ROLLBACK b1: $n restored tree differs - NOT restarting; pre-copy at $PODRUN/precopy/$n"; exit 1; }
    log "ROLLBACK b1: $n restored (hash-identical to pre-change)"
  done
  if [ "$RESTART_ISSUED" = 1 ]; then
    restart_ha || log "ROLLBACK b1: restart did not happen"
    gate_running || { log "ROLLBACK b1: RUNNING gate failed - manual action; backup $SNAP"; print_backup_restore; exit 1; }
    sleep 60; b1_entries >| "$WORK/entries.rb"; b1_entity_counts >| "$WORK/counts.rb"
    b1_eval "$WORK/counts.before" "$WORK/counts.rb" "$WORK/entries.before" "$WORK/entries.rb" | sed 's/^/[after rollback]/' || log "ROLLBACK b1: post-rollback entity gate not met yet (report)"
  fi
  log "RESULT b1 live=ROLLED-BACK"
}
run_b1() {
  window_guard; ha_preflight
  local pin NAME
  for pin in "${B1_PINS[@]}"; do fetch_integration "$pin"; done
  log "registry hint from brief: $B1_REG_HINT"
  b1_entries >| "$WORK/entries.before"; sed 's/^/[baseline entry] /' "$WORK/entries.before"
  b1_entity_counts >| "$WORK/counts.before"; sed 's/^/[baseline registry\/available] /' "$WORK/counts.before"
  storage_versions >| "$WORK/storage.before"; log ".storage versions recorded ($(wc -l < "$WORK/storage.before" | tr -d ' ') files):"
  sed 's/^/  [.storage] /' "$WORK/storage.before"
  entry_versions "$B1_DOMS" >| "$WORK/entryv.before"; sed 's/^/  [entry version] /' "$WORK/entryv.before"
  local et; et="$(err_total)"; log "ERROR lines in current log: total $et; these domains: $(err_count "${B1_DOMS//,/|}")"
  [ "$et" -gt 0 ] || log "WARN: 0 ERROR lines in the whole log - the error gate cannot prove it is not blind"
  for pin in "${B1_PINS[@]}"; do IFS='|' read -r NAME _ <<<"$pin"
    log "[$NAME] installed now: $(KX python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$CC/$NAME/manifest.json")"
  done
  local rm_pending=0
  if KX test -e "$TRASH_ROOT/restart-pending" 2>/dev/null; then rm_pending=1; log "REMOVE integrations are pending a restart: this b1 restart covers them"; fi
  restart_guard
  ha_backup_gate
  for pin in "${B1_PINS[@]}"; do IFS='|' read -r NAME _ <<<"$pin"
    precopy "$CC/$NAME" "$NAME"; push_dir "$WORK/b1/$NAME/x" "$PODRUN/stage/$NAME"
  done
  # gate self-test (dry-run and live): unchanged state must PASS, a synthetic drop must FAIL
  if b1_eval "$WORK/counts.before" "$WORK/counts.before" "$WORK/entries.before" "$WORK/entries.before" >/dev/null; then log "gate self-test: identical state PASS"; else die "gate self-test: identical state FAILED"; fi
  awk '{print $1, $2, ($3>0?int($3*0.9):0)}' "$WORK/counts.before" >| "$WORK/counts.synthetic"
  if b1_eval "$WORK/counts.before" "$WORK/counts.synthetic" "$WORK/entries.before" "$WORK/entries.before" >/dev/null; then die "gate self-test: synthetic 10% drop PASSED (gate blind)"; else log "gate self-test: synthetic 10% availability drop FAIL (as required)"; fi
  if [ "$DRY" = 1 ]; then
    selftest_traps
    log "DRY-RUN b1 complete: no swap, no restart, no PVC write (staged in pod $PODRUN)"; log "RESULT b1 dry-run=PASS"; return 0
  fi
  # ---- live
  B1_SWAPPED=""; ROLLBACK_FN=b1_rollback; CHANGE_STARTED=1
  KX mkdir -p "$PODRUN/old"
  for pin in "${B1_PINS[@]}"; do IFS='|' read -r NAME _ <<<"$pin"
    KX mv "$CC/$NAME" "$PODRUN/old/$NAME"; B1_SWAPPED="$B1_SWAPPED $NAME"
    KX mv "$PODRUN/stage/$NAME" "$CC/$NAME"; log "[$NAME] swapped (old kept at $PODRUN/old/$NAME)"
  done
  restart_ha || fail_and_rollback "HA did not restart"
  gate_running || fail_and_rollback "/api/config not 200+RUNNING within ${GATE_SECONDS}s"
  log "entity/entry gate: poll every 30s up to ${ENT_GATE_SECONDS}s"
  local t1=$SECONDS pass=1
  while :; do
    b1_entries >| "$WORK/entries.after" || true; b1_entity_counts >| "$WORK/counts.after" || true
    if b1_eval "$WORK/counts.before" "$WORK/counts.after" "$WORK/entries.before" "$WORK/entries.after" >| "$WORK/eval.txt"; then pass=0; fi
    log "t=$((SECONDS - t1))s"; cat "$WORK/eval.txt"
    [ "$pass" = 0 ] && break
    [ $((SECONDS - t1)) -lt "$ENT_GATE_SECONDS" ] || break
    sleep 30
  done
  [ "$pass" = 0 ] || fail_and_rollback "entity/entry gate"
  local cc; cc="$(check_config || echo error)"; log "check_config: $cc"; [ "$cc" = valid ] || fail_and_rollback "check_config $cc"
  local e1; e1="$(err_count "${B1_DOMS//,/|}")"; log "ERROR lines for these domains since restart: $e1"
  err_by_logger "${B1_DOMS//,/|}" | sed 's/^/  [by logger] /'
  [ "$e1" = 0 ] || fail_and_rollback "$e1 ERROR lines for the updated domains"
  storage_versions >| "$WORK/storage.after"; entry_versions "$B1_DOMS" >| "$WORK/entryv.after"
  local moved; moved="$(storage_moved "$WORK/storage.before" "$WORK/storage.after")"
  log ".storage versions moved: ${moved:-none}; entry versions: $(cmp -s "$WORK/entryv.before" "$WORK/entryv.after" && echo unchanged || echo CHANGED)"
  diff "$WORK/entryv.before" "$WORK/entryv.after" | sed 's/^/  /' || true
  for pin in "${B1_PINS[@]}"; do IFS='|' read -r NAME _ <<<"$pin"
    log "[$NAME] installed now: $(KX python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$CC/$NAME/manifest.json")"
  done
  if [ "$rm_pending" = 1 ]; then
    local er; er="$(err_count "$(IFS='|'; echo "${RM_INTEGRATIONS[*]}")")"; log "REMOVE (deferred) check: ERROR lines for removed integrations: $er"
    if [ "$er" = 0 ]; then KX mv "$TRASH_ROOT/restart-pending" "$TRASH_ROOT/restart-done-$RUN_TS"; log "REMOVE restart covered: marker -> restart-done-$RUN_TS"
    else log "REMOVE deferred check FAILED: run '$0 remove --rollback <trash run dir from restart-pending>' (b1 itself passed)"; fi
  fi
  LIVE_OK=1; CHANGE_STARTED=0
  log "RESULT b1 live=PASS ($SNAP; old dirs $PODRUN/old; pre-copies $PODRUN/precopy)"
}

# ================================================================================================================
# B2 / B3 frontend
# ================================================================================================================
FE_SWAPPED=""; FE_RES_OLD="$WORK/res-old.jsonl"; LV_SAVED=""
lv_cmp() { # lv_cmp <served json file> <dashboard> -> before | after | other   (key-sorted compare)
  jq -S . "$1" >| "$WORK/lvc-x.json" 2>/dev/null || { echo other; return 0; }
  jq -S . "$PRIV/lovelace-$2.before.json" >| "$WORK/lvc-b.json"
  if cmp -s "$WORK/lvc-x.json" "$WORK/lvc-b.json"; then echo before; return 0; fi
  if [ -s "$PRIV/lovelace-$2.after.json" ]; then
    jq -S . "$PRIV/lovelace-$2.after.json" >| "$WORK/lvc-a.json"
    cmp -s "$WORK/lvc-x.json" "$WORK/lvc-a.json" && { echo after; return 0; }
  fi
  echo other
}
lv_state() { # lv_state <dashboard> -> before | after | other | unreadable  (what HA serves NOW)
  local r; r="$(ws1 "{\"type\":\"lovelace/config\",\"url_path\":\"$1\"}" 2>/dev/null || true)"
  [ "$(jq -r '.success // false' <<<"$r" 2>/dev/null)" = true ] || { echo unreadable; return 0; }
  jq -c .result <<<"$r" >| "$WORK/lvs-$1.json"; lv_cmp "$WORK/lvs-$1.json" "$1"
}
lv_wait() { # lv_wait <dashboard> <before|after> <max s>: poll the served config until it equals the wanted one
  local d="$1" want="$2" max="$3" t0=$SECONDS got=unreadable
  while :; do
    got="$(lv_state "$d")"; [ "$got" = "$want" ] && { echo "$got"; return 0; }
    [ $((SECONDS - t0)) -ge "$max" ] && break
    sleep 3
  done
  echo "$got"; return 1
}
fe_rollback() {
  log "ROLLBACK frontend: restore dirs, resource URLs$([ -n "$LV_SAVED" ] && echo ", lovelace configs")"
  local d r old
  if [ -n "$LV_SAVED" ]; then
    for d in $LV_SAVED; do   # v6 (F6): LV_SAVED is set BEFORE the save; the actual served config decides what to do
      if [ "$(lv_state "$d")" = before ]; then log "ROLLBACK: $d config is already the pre-change config - nothing to restore"; continue; fi
      ws "[$(jq -c --arg u "$d" '{type:"lovelace/config/save",url_path:$u,config:.}' "$PRIV/lovelace-$d.before.json")]" >/dev/null || log "ROLLBACK: $d save call returned an error - checking the served config"
      if lv_wait "$d" before 60 >/dev/null; then log "ROLLBACK: $d config restored (read back = pre-change)"
      else log "ROLLBACK: $d config restore FAILED (file $PRIV/lovelace-$d.before.json + $PODRUN/lovelace-$d.before.json)"; fi
    done
  fi
  for d in $FE_SWAPPED; do
    KX mkdir -p "$PODRUN/failed"
    if KX test -e "$WWW/$d"; then KX mv "$WWW/$d" "$PODRUN/failed/$d"; fi
    KX mv "$PODRUN/old/$d" "$WWW/$d"
    [ "$(tree_pod "$WWW/$d")" = "$(cat "$WORK/pre-$d.tree")" ] && log "ROLLBACK: $d dir restored (hash-identical)" || log "ROLLBACK: $d dir differs from pre-change! pre-copy $PODRUN/precopy/$d"
  done
  while read -r r; do
    [ -n "$r" ] || continue
    ws "[$(jq -c '{type:"lovelace/resources/update",resource_id:.id,res_type:.type,url:.url}' <<<"$r")]" >/dev/null && log "ROLLBACK: resource $(jq -r .url <<<"$r") restored" || log "ROLLBACK: resource restore FAILED $(jq -r .url <<<"$r")"
  done < "$FE_RES_OLD"
  while read -r r; do
    [ -n "$r" ] || continue
    old="$(jq -r .url <<<"$r")"; d="$(echo "$old" | cut -d/ -f4)"
    url_bytes_check "$old" "$(cat "$WORK/oldmain-$d.sha")" && log "ROLLBACK: $old serves the old bytes again" || log "ROLLBACK: $old does NOT serve old bytes"
  done < "$FE_RES_OLD"
  log "RESULT $BATCH live=ROLLED-BACK"
}
fe_stage_and_swap() { # fe_stage_and_swap <pin lines...> : pre-copy, stage, (live) swap + resource bump
  local pin DIR MAINJS VTOK res oldurl newurl path
  : >| "$FE_RES_OLD"
  for pin in "$@"; do
    IFS='|' read -r DIR _ _ _ _ _ MAINJS _ VTOK <<<"$pin"
    res="$(res_for "$DIR")"; oldurl="$(jq -r .url <<<"$res")"; path="${oldurl%%\?*}"
    [ "$path" = "/local/community/$DIR/$MAINJS" ] || die "[$DIR] resource path $path != expected /local/community/$DIR/$MAINJS"
    curl -fsS -o "$WORK/old-$DIR.js" "$HA_BASE$path"; sha "$WORK/old-$DIR.js" >| "$WORK/oldmain-$DIR.sha"
    log "[$DIR] resource $(jq -r .id <<<"$res") url=$oldurl (old main js ${MAINJS} sha256 $(cut -c1-16 "$WORK/oldmain-$DIR.sha"))"
    echo "$res" >> "$FE_RES_OLD"
    precopy "$WWW/$DIR" "$DIR"; push_dir "$WORK/cards/$DIR/x" "$PODRUN/stage/$DIR"
  done
  cp "$FE_RES_OLD" "$PRIV/resources-before.jsonl"
  [ "$DRY" = 1 ] && return 0
  ROLLBACK_FN=fe_rollback; CHANGE_STARTED=1
  KX mkdir -p "$PODRUN/old"
  for pin in "$@"; do
    IFS='|' read -r DIR _ _ _ _ _ MAINJS _ VTOK <<<"$pin"
    KX mv "$WWW/$DIR" "$PODRUN/old/$DIR"; FE_SWAPPED="$FE_SWAPPED $DIR"
    KX mv "$PODRUN/stage/$DIR" "$WWW/$DIR"; log "[$DIR] swapped (old kept at $PODRUN/old/$DIR)"
    res="$(grep "/local/community/$DIR/" "$FE_RES_OLD")"
    newurl="/local/community/$DIR/$MAINJS?v=chg010-$VTOK"
    ws "[$(jq -c --arg u "$newurl" '{type:"lovelace/resources/update",resource_id:.id,res_type:.type,url:$u}' <<<"$res")]" >/dev/null
    log "[$DIR] resource url -> $newurl"
  done
  local now; now="$(resources)"
  for pin in "$@"; do IFS='|' read -r DIR _ _ _ _ _ MAINJS _ VTOK <<<"$pin"
    jq -e --arg u "/local/community/$DIR/$MAINJS?v=chg010-$VTOK" 'map(.url)|index($u)' <<<"$now" >/dev/null || fail_and_rollback "[$DIR] resource readback missing new url"
  done
  log "resource readback: all new URLs present"
}
fe_bytes_gate() {
  local pin DIR MAINJS VTOK
  for pin in "$@"; do IFS='|' read -r DIR _ _ _ _ _ MAINJS _ VTOK <<<"$pin"
    url_bytes_check "/local/community/$DIR/$MAINJS?v=chg010-$VTOK" "$(cat "$WORK/cards/$DIR/mainjs.sha")" || return 1
  done
}
calendar_card_json() { # first calendar-card-pro card config from the two dashboards -> private file (never evidence)
  ws '[{"type":"lovelace/config","url_path":"dashboard-keuken"},{"type":"lovelace/config","url_path":"dashboard-tsv"}]' \
    | jq -c -s '[.[].result|..|objects|select(.type? == "custom:calendar-card-pro")][0] // empty' >| "$PRIV/calendar-card.json"
  [ -s "$PRIV/calendar-card.json" ] || die "no calendar-card-pro card found in keuken/tsv"
}
clock_cards_v3() { # stdin: lovelace/config results -> 0 when there is >=1 clock-weather card and all have the v3 "sections"
  jq -s -e '[.[].result|..|objects|select(.type? == "custom:clock-weather-card")] | length > 0 and all(has("sections"))' >/dev/null
}
run_b2() {
  window_guard; ha_preflight
  local pin DIR B ARGS=() SL=() v view els
  for pin in "${B2_PINS[@]}"; do fetch_cardset "$pin"; done
  calendar_card_json
  ws '[{"type":"lovelace/config","url_path":"dashboard-keuken"},{"type":"lovelace/config","url_path":"dashboard-tsv"}]' \
    | clock_cards_v3 || die "clock-weather cards are not all v3 config: run batch b3 first"
  for pin in "${B2_PINS[@]}"; do IFS='|' read -r DIR _ _ _ _ _ _ B _ <<<"$pin"
    [ -n "$B" ] && ARGS+=(--expect-console="$B"); SL+=(--serve-local="/local/community/$DIR/=$WORK/cards/$DIR/x")
  done
  # baseline must be clean, else the gate cannot tell
  for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
    # shellcheck disable=SC2046
    kv base "$view" --check-no-card-errors $(view_elements_args "$els") || die "baseline kiosk check failed on $view - not starting"
  done
  fe_stage_and_swap "${B2_PINS[@]}"
  if [ "$DRY" = 1 ]; then
    log "canary: NEW card files served to a headless browser only (server untouched)"
    for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
      # shellcheck disable=SC2046
      kv canary "$view" --check-no-card-errors "${SL[@]}" ${ARGS[@]+"${ARGS[@]}"} --render-card="$PRIV/calendar-card.json" $(view_elements_args "$els") \
        || die "canary failed on $view"
    done
    log "negative self-test: block the mushroom bundle -> the gate must FAIL"
    if kv negative "dashboard-keuken/keuken" --check-no-card-errors --block-url='**/lovelace-mushroom/mushroom.js*' --expect-element=mushroom-template-card; then
      die "negative self-test PASSED - gate is blind"; else log "negative self-test FAIL as required"; fi
    selftest_traps
    log "DRY-RUN b2 complete: no PVC write, no resource change"; log "RESULT b2 dry-run=PASS"; return 0
  fi
  fe_bytes_gate "${B2_PINS[@]}" || fail_and_rollback "resource bytes"
  for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
    # shellcheck disable=SC2046
    kv after "$view" --check-no-card-errors ${ARGS[@]+"${ARGS[@]}"} --render-card="$PRIV/calendar-card.json" $(view_elements_args "$els") \
      || fail_and_rollback "kiosk check $view"
  done
  LIVE_OK=1; CHANGE_STARTED=0
  log "NOTE marketplace still lists the old versions (bookkeeping only; do not press its install). Tablet picks the new JS up at its 04:10 start-URL reload (automation 1740400003) or via b3."
  log "RESULT b2 live=PASS (old dirs $PODRUN/old, pre-copies $PODRUN/precopy, resources before: $PRIV/resources-before.jsonl)"
}
B3_TRANSFORM_PY='
import json, sys
cfg = json.load(open(sys.argv[1])); old = json.loads(sys.argv[2]); new = json.loads(sys.argv[3])
hits = []
def walk(o, path):
    if isinstance(o, dict):
        if o.get("type") == "custom:clock-weather-card": hits.append(path)
        for k, v in o.items(): walk(v, path + [k])
    elif isinstance(o, list):
        for i, v in enumerate(o): walk(v, path + [i])
walk(cfg, [])
if len(hits) != 1: sys.exit("expected exactly 1 clock-weather-card, found %d" % len(hits))
ref = cfg
for k in hits[0][:-1]: ref = ref[k]
cur = ref[hits[0][-1]]
if cur != old: sys.exit("card at %s differs from the pinned v2 config: %s" % (hits[0], json.dumps(cur, sort_keys=True)))
if sys.argv[4] == "apply": ref[hits[0][-1]] = new
elif sys.argv[4] == "check-new":
    if cur != new: sys.exit("not the v3 config")
json.dump(cfg, sys.stdout, separators=(",", ":"))
print("card path", hits[0], file=sys.stderr)
'
B3_CHECK_PY='
import json, sys
cfg = json.load(open(sys.argv[1])); want = json.loads(sys.argv[2]); n = 0
def walk(o):
    global n
    if isinstance(o, dict):
        if o.get("type") == "custom:clock-weather-card":
            n += 1
            if o != want: sys.exit("card != v3 target: " + json.dumps(o, sort_keys=True))
        for v in o.values(): walk(v)
    elif isinstance(o, list):
        for v in o: walk(v)
walk(cfg); sys.exit(0 if n == 1 else "found %d cards" % n)
'
run_b3() {
  window_guard; ha_preflight
  local DIR B v view els d old new
  fetch_cardset "$B3_PIN"; IFS='|' read -r DIR _ _ _ _ _ _ B _ <<<"$B3_PIN"
  printf '%s' "$B3_KEUKEN_V3" >| "$PRIV/cwc-keuken-v3.json"; printf '%s' "$B3_TSV_V3" >| "$PRIV/cwc-tsv-v3.json"
  log "v3 target keuken: $B3_KEUKEN_V3"; log "v3 target tsv:    $B3_TSV_V3"
  for d in dashboard-keuken dashboard-tsv; do
    ws1 "{\"type\":\"lovelace/config\",\"url_path\":\"$d\"}" | jq -c .result >| "$PRIV/lovelace-$d.before.json"
    [ "$d" = dashboard-keuken ] && { old="$B3_KEUKEN_V2"; new="$B3_KEUKEN_V3"; } || { old="$B3_TSV_V2"; new="$B3_TSV_V3"; }
    python3 -I -c "$B3_TRANSFORM_PY" "$PRIV/lovelace-$d.before.json" "$old" "$new" apply >| "$PRIV/lovelace-$d.after.json" 2>| "$WORK/tr-$d.err" \
      || die "$d: $(cat "$WORK/tr-$d.err")"
    log "$d: $(cat "$WORK/tr-$d.err"); saved previous config sha256 $(sha "$PRIV/lovelace-$d.before.json") ($(wc -c < "$PRIV/lovelace-$d.before.json" | tr -d ' ') bytes, private)"
    python3 -I -c "$B3_CHECK_PY" "$PRIV/lovelace-$d.after.json" "$new" || die "$d: transformed config check failed"
  done
  for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
    # shellcheck disable=SC2046
    kv base "$view" --check-no-card-errors $(view_elements_args "$els") || die "baseline kiosk check failed on $view - not starting"
  done
  fe_stage_and_swap "$B3_PIN"
  if [ "$DRY" = 1 ]; then
    log "canary: v3.1.0 files served to a headless browser; both v3 card configs rendered via HA card helpers"
    for v in "dashboard-keuken/keuken" "dashboard-tsv/tsv_kantoor"; do
      kv canary "$v" --check-no-card-errors --serve-local="/local/community/$DIR/=$WORK/cards/$DIR/x" --expect-console="$B" \
        --render-card="$PRIV/cwc-keuken-v3.json" --render-card="$PRIV/cwc-tsv-v3.json" --expect-element=clock-weather-card || die "canary failed on $v"
    done
    log "negative self-test: invalid v3 value must raise a card error"
    printf '%s' '{"type":"custom:clock-weather-card","entity":"weather.forecast_thuis","sections":{"forecast_list":{"count":"drie"}}}' >| "$PRIV/cwc-invalid.json"
    if kv negative "dashboard-tsv/tsv_kantoor" --check-no-card-errors --serve-local="/local/community/$DIR/=$WORK/cards/$DIR/x" --render-card="$PRIV/cwc-invalid.json"; then
      die "negative self-test PASSED - gate is blind to v3 config errors"; else log "negative self-test FAIL as required"; fi
    selftest_traps
    log "DRY-RUN b3 complete: no PVC write, no resource change, no lovelace save"; log "RESULT b3 dry-run=PASS"; return 0
  fi
  for d in dashboard-keuken dashboard-tsv; do KXI python3 -I -c 'import sys;open(sys.argv[1],"x").write(sys.stdin.read())' "$PODRUN/lovelace-$d.before.json" < "$PRIV/lovelace-$d.before.json"; done
  log "rollback material also on PVC: $PODRUN/lovelace-*.before.json"
  local lvs
  for d in dashboard-keuken dashboard-tsv; do
    # v6 (Argus F6): mark the dashboard for rollback BEFORE the save. A dropped WS after HA persisted the config can
    # no longer hide it; fe_rollback reads what HA serves and restores only when it is not the pre-change config.
    LV_SAVED="$LV_SAVED $d"
    ws "[$(jq -c --arg u "$d" '{type:"lovelace/config/save",url_path:$u,config:.}' "$PRIV/lovelace-$d.after.json")]" >/dev/null \
      || log "$d save call returned an error/no ack - reading the served config"
    # wait for the ACTUAL served state (no fixed sleep): pass only when HA serves exactly the saved config
    lvs="$(lv_wait "$d" after 60)" || fail_and_rollback "$d served config is '$lvs' after 60 s, not the saved config"
    cp "$WORK/lvs-$d.json" "$PRIV/lovelace-$d.readback.json"
    log "$d saved + read back identical"
  done
  fe_bytes_gate "$B3_PIN" || fail_and_rollback "resource bytes"
  for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
    # shellcheck disable=SC2046
    kv after "$view" --check-no-card-errors --expect-console="$B" $(view_elements_args "$els") || fail_and_rollback "kiosk check $view"
  done
  LIVE_OK=1; CHANGE_STARTED=0
  if [ "$TABLET_RELOAD" = 1 ]; then
    local b0 b1v
    b0="$(st "$TABLET_BUTTON")"
    if [ "$b0" = unavailable ]; then log "tablet button unavailable - tablet reloads at 04:10 via automation 1740400003"
    else
      svc button press "$TABLET_BUTTON"; sleep 20; b1v="$(st "$TABLET_BUTTON")"
      log "tablet start-URL reload: button state $b0 -> $b1v; current page path $(st "$TABLET_PAGE" | sed -E 's#^https?://[^/]+##')"
    fi
  fi
  log "kantoor ThinkSmartView is off/unavailable (FKB button unavailable): it loads the new card when it is next switched on"
  log "RESULT b3 live=PASS (configs before: $PRIV + $PODRUN; old dir $PODRUN/old)"
}

# ================================================================================================================
# B4 Shelly / B5 Zigbee
# ================================================================================================================
switch_for() { # same-device switch of an update entity (exactly one)
  local dev
  reg_all >/dev/null
  dev="$(jq -r --arg e "$1" '.result[]|select(.entity_id==$e)|.device_id' "$WORK/reg-all.json")"
  [ -n "$dev" ] && [ "$dev" != null ] || die "$1 has no device"
  jq -r --arg d "$dev" '[.result[]|select(.device_id==$d and (.entity_id|startswith("switch.")) and .disabled_by==null)|.entity_id]|if length==1 then .[0] else error("switch count \(length)") end' "$WORK/reg-all.json"
}
fw_read() { # fw_read <state json> -> "installed<US>latest<US>in_progress" (US=0x1f; v4: no jq //, it eats false)
  jq -r '[(.attributes.installed_version | if . == null then "?" else tostring end),
          (.attributes.latest_version | if . == null then "?" else tostring end),
          (.attributes.in_progress | if . == null then "?" else tostring end)] | join("\u001f")' <<<"$1"
}
fw_verdict() { # fw_verdict <installed> <latest> <in_progress> <target> <allow_newer 0|1> -> PASS | WAIT | FAIL
  # PASS: in_progress=="false" AND installed==target; or (allow_newer=1, b5 only) installed is a numerically newer
  # build than target AND installed==latest. WAIT: in_progress is anything but "false". FAIL: everything else.
  local inst="$1" lat="$2" prog="$3" tgt="$4" newer="$5"
  [ "$prog" = false ] || { echo WAIT; return 0; }
  [ "$inst" = "$tgt" ] && { echo PASS; return 0; }
  if [ "$newer" = 1 ] && [[ "$inst" =~ ^[0-9]{1,15}$ ]] && [[ "$tgt" =~ ^[0-9]{1,15}$ ]] && [ "$inst" = "$lat" ] \
     && [ $((10#$inst)) -gt $((10#$tgt)) ]; then echo PASS; return 0; fi
  echo FAIL
}
fw_selftest() { # dry-run: synthetic state JSON through fw_read + fw_verdict; any mismatch is RED
  local c n=0 bad=0 json tgt newer want got r n_ i_ l_ p_
  for c in \
    'b4 in_progress false + target|{"attributes":{"installed_version":"2.1.1","latest_version":"2.1.1","in_progress":false}}|2.1.1|0|PASS' \
    'b4 in_progress true|{"attributes":{"installed_version":"2.0.0","latest_version":"2.1.1","in_progress":true}}|2.1.1|0|WAIT' \
    'b4 in_progress null|{"attributes":{"installed_version":"2.0.0","latest_version":"2.1.1","in_progress":null}}|2.1.1|0|WAIT' \
    'b4 in_progress absent|{"attributes":{"installed_version":"2.1.1","latest_version":"2.1.1"}}|2.1.1|0|WAIT' \
    'b4 in_progress percent|{"attributes":{"installed_version":"2.0.0","latest_version":"2.1.1","in_progress":40}}|2.1.1|0|WAIT' \
    'b4 older|{"attributes":{"installed_version":"2.0.0","latest_version":"2.1.1","in_progress":false}}|2.1.1|0|FAIL' \
    'b4 newer (strict)|{"attributes":{"installed_version":"2.2.1","latest_version":"2.2.1","in_progress":false}}|2.1.1|0|FAIL' \
    'b5 newer = latest|{"attributes":{"installed_version":"423900805","latest_version":"423900805","in_progress":false}}|423114373|1|PASS' \
    'b5 newer != latest|{"attributes":{"installed_version":"423900805","latest_version":"424000000","in_progress":false}}|423114373|1|FAIL' \
    'b5 older|{"attributes":{"installed_version":"421410437","latest_version":"423114373","in_progress":false}}|423114373|1|FAIL' \
    'b5 target|{"attributes":{"installed_version":"423114373","latest_version":"423114373","in_progress":false}}|423114373|1|PASS' \
    'b5 newer in progress|{"attributes":{"installed_version":"423900805","latest_version":"423900805","in_progress":true}}|423114373|1|WAIT' \
    'b5 non-numeric|{"attributes":{"installed_version":"x9","latest_version":"x9","in_progress":false}}|423114373|1|FAIL' \
    'empty state {}|{}|2.1.1|0|WAIT'; do
    IFS='|' read -r n_ json tgt newer want <<<"$c"
    IFS=$'\x1f' read -r i_ l_ p_ <<<"$(fw_read "$json")"
    got="$(fw_verdict "$i_" "$l_" "$p_" "$tgt" "$newer")"; n=$((n + 1))
    if [ "$got" = "$want" ]; then r=ok; else r=MISMATCH; bad=$((bad + 1)); fi
    log "FWSELFTEST $r: $n_ (installed=$i_ latest=$l_ in_progress=$p_ target=$tgt newer=$newer) -> $got (want $want)"
  done
  log "FWSELFTEST v3 regression: old expr on in_progress=false gives '$(jq -r '.attributes.in_progress // "?"' <<<'{"attributes":{"in_progress":false}}')', v4 gives '$(fw_read '{"attributes":{"in_progress":false}}' | cut -d $'\x1f' -f3)'"
  [ "$bad" = 0 ] || { log "FWSELFTEST FAIL: $bad of $n cases"; log "RESULT $BATCH $MODE=FAIL"; exit 1; }
  log "FWSELFTEST PASS: $n of $n cases"
}
fw_one() { # fw_one <update entity> <target version> <max wait s> [allow_newer 0|1, b5 only] -> 0 ok
  local e="$1" tgt="$2" wait="$3" newer="${4:-0}" sw j inst lat prog pre swnow t0 v
  j="$(state_json "$e")"; inst="$(jq -r .attributes.installed_version <<<"$j")"; lat="$(jq -r .attributes.latest_version <<<"$j")"; prog="$(jq -r .attributes.in_progress <<<"$j")"
  sw="$(switch_for "$e")"; pre="$(st "$sw")"
  log "[$e] installed=$inst latest=$lat in_progress=$prog switch=$sw pre-state=$pre"
  [ "$inst" = "$tgt" ] && { log "[$e] already on $tgt - nothing to do"; return 0; }
  [ "$newer" = 1 ] && [ "$(fw_verdict "$inst" "$lat" "$prog" "$tgt" 1)" = PASS ] \
    && { log "[$e] already on newer build $inst (= latest, > $tgt) - nothing to do"; return 0; }
  [ "$lat" = "$tgt" ] || { log "[$e] latest_version $lat != $tgt - refusing"; return 1; }
  [ "$prog" = false ] || { log "[$e] already in progress - refusing"; return 1; }
  case "$pre" in on|off) ;; *) log "[$e] switch $sw is $pre - refusing"; return 1 ;; esac
  [ "$DRY" = 1 ] && { svc update install "$e"; return 0; }
  t0=$SECONDS   # the wait budget includes the install call itself (shelly/mqtt return after triggering the OTA)
  SVC_TIMEOUT=$wait svc update install "$e" || log "[$e] install call returned an error/timeout - polling state anyway"
  while [ $((SECONDS - t0)) -lt "$wait" ]; do
    j="$(state_json "$e" 2>/dev/null || echo '{}')"; IFS=$'\x1f' read -r inst lat prog <<<"$(fw_read "$j")"
    swnow="$(st "$sw" 2>/dev/null || echo '?')"; v="$(fw_verdict "$inst" "$lat" "$prog" "$tgt" "$newer")"
    if [ "$v" = PASS ] && [ "$swnow" = "$pre" ]; then log "[$e] OK after $((SECONDS - t0))s: installed=$inst latest=$lat switch=$swnow"; return 0; fi
    sleep 15
  done
  log "[$e] NOT OK after ${wait}s: installed=$inst in_progress=$prog switch=$swnow (pre $pre)"
  if [ "$swnow" != "$pre" ] && { [ "$pre" = on ] || [ "$pre" = off ]; } && { [ "$swnow" = on ] || [ "$swnow" = off ]; }; then
    svc switch "turn_$pre" "$sw"; sleep 10; log "[$e] switch restored to pre-state: $(st "$sw")"
  fi
  return 1
}
run_b4() {
  window_guard; ha_preflight
  local e
  for e in "${B4_ENTITIES[@]}"; do
    [ "$(reg_all | jq -r --arg e "$e" '.result[]|select(.entity_id==$e)|.platform')" = shelly ] || die "$e is not a shelly entity"
  done
  [ "$DRY" = 1 ] && fw_selftest
  if [ "$DRY" = 1 ]; then   # v5 self-test: a member is accepted, an unknown entity is refused
    if b4_member "${B4_ENTITIES[0]}" && ! b4_member update.bogus_firmware; then log "SKIPSELFTEST PASS: member accepted, update.bogus_firmware refused"
    else die "SKIPSELFTEST FAIL: --skip membership check is wrong"; fi
  fi
  local skipped_list=""
  for e in "${B4_ENTITIES[@]}"; do
    if b4_skipped "$e"; then log "[$e] SKIPPED by operator"; skipped_list="$skipped_list $e"; continue; fi
    fw_one "$e" "$B4_TARGET" "$B4_WAIT" 0 || { log "STOP b4: $e failed - no further devices"; log "RESULT b4 $MODE=FAIL skipped:${skipped_list:- none}"; exit 1; }
  done
  [ "$DRY" = 1 ] && { selftest_traps; log "RESULT b4 dry-run=PASS skipped:${skipped_list:- none}"; return 0; }
  log "RESULT b4 live=PASS skipped:${skipped_list:- none}"
}
run_b5() {
  window_guard; ha_preflight
  is_ups "$B5_ENTITY" && die "B5 entity is UPS feed"
  local bridge; bridge="$(st binary_sensor.zigbee2mqtt_bridge_connection_state)"; log "Z2M bridge connection: $bridge"; [ "$bridge" = on ] || die "Z2M bridge not connected"
  log "UPS-feed guard: $(for e in "${UPS_FEED[@]}"; do printf '%s ' "$e"; done)are refused by svc(); self-test:"
  local gout  # self-test in a subshell aimed at an unreachable API, so even a broken guard cannot act
  gout="$( (DRY=0; HA_BASE=https://127.0.0.1:9; svc update install "${UPS_FEED[0]}") 2>&1 || true)"
  case "$gout" in *REFUSED*) log "  install on ${UPS_FEED[0]} REFUSED as required" ;; *) die "UPS guard self-test failed" ;; esac
  gout="$( (DRY=0; HA_BASE=https://127.0.0.1:9; svc update install "${UPS_FEED[1]}") 2>&1 || true)"
  case "$gout" in *REFUSED*) log "  install on ${UPS_FEED[1]} REFUSED as required" ;; *) die "UPS guard self-test failed" ;; esac
  gout="$( (DRY=0; HA_BASE=https://127.0.0.1:9; svc button press button.sonos_keuken_herstarten) 2>&1 || true)"
  case "$gout" in *REFUSED*) log "  herstarten button REFUSED as required" ;; *) die "button guard self-test failed" ;; esac
  gout="$( (DRY=0; HA_BASE=https://127.0.0.1:9; svc update install update.sonos_keuken_beta_firmware) 2>&1 || true)"
  case "$gout" in *REFUSED*) log "  beta firmware entity REFUSED as required" ;; *) die "beta guard self-test failed" ;; esac
  [ "$DRY" = 1 ] && fw_selftest
  fw_one "$B5_ENTITY" "$B5_TARGET" "$B5_WAIT" 1 || { log "RESULT b5 $MODE=FAIL"; exit 1; }
  [ "$DRY" = 1 ] && { selftest_traps; log "RESULT b5 dry-run=PASS"; return 0; }
  log "RESULT b5 live=PASS"
}

# ================================================================================================================
# SKIP
# ================================================================================================================
run_skip() {
  ha_preflight
  local e inst lat sk v want
  for e in "${SKIP_ENTITIES[@]}"; do
    inst="$(attr "$e" installed_version)"; lat="$(attr "$e" latest_version)"; sk="$(attr "$e" skipped_version)"
    log "[$e] state=$(st "$e") installed=$inst latest=$lat skipped=$sk platform=$(reg_all | jq -r --arg e "$e" '.result[]|select(.entity_id==$e)|.platform')"
    case "$e" in
      update.powercalc_update) want=1.27.0; v="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/powercalc/manifest.json"))["version"])')" ;;
      update.flightradar24_update) want=2.6.0; v="$(KX python3 -I -c 'import json;print(json.load(open("/config/custom_components/flightradar24/manifest.json"))["version"])')" ;;
      *) want=""; v="" ;;
    esac
    if [ -n "$want" ]; then
      [ "${v#v}" = "$want" ] || die "[$e] on-disk manifest is $v, not $want - not stale, refusing to skip"
      [ "${lat#v}" = "$want" ] || die "[$e] latest_version $lat != on-disk $want - refusing"
      log "[$e] on-disk manifest $v == latest $lat: stale marketplace bookkeeping -> skip"
    else
      log "[$e] reason: feeds the cluster/server UPS - never OTA -> skip $lat"
    fi
    [ "$sk" = "$lat" ] && { log "[$e] already skipped"; continue; }
    ws_write "[{\"type\":\"call_service\",\"domain\":\"update\",\"service\":\"skip\",\"target\":{\"entity_id\":\"$e\"}}]" >/dev/null
    if [ "$DRY" = 0 ]; then
      local t0=$SECONDS   # v6: wait for the actual state (max 60 s), not a fixed 2 s sleep
      while :; do sk="$(attr "$e" skipped_version)"; [ "$sk" = "$lat" ] && break; [ $((SECONDS - t0)) -ge 60 ] && break; sleep 2; done
      [ "$sk" = "$lat" ] || die "[$e] readback skipped_version=$sk != $lat after 60 s"
      log "[$e] readback: skipped_version=$sk state=$(st "$e")"
    fi
  done
  [ "$DRY" = 1 ] && { log "RESULT skip dry-run=PASS"; return 0; }
  log "RESULT skip live=PASS"
}

# ================================================================================================================
# REMOVE (AGR-131)
# ================================================================================================================
RM_DIR=""; RM_MOVED_INT=0
remove_rollback_dir() { # remove_rollback_dir <trash run dir>: mv everything back + recreate resources
  local dir="$1" line kind name r real
  # v6 (Argus F10): only a run dir directly under $TRASH_ROOT, also after resolving symlinks in the pod
  rollback_dir_ok "$dir" || die "REFUSED: rollback dir $dir is not /config/.trash-$CHG/<run-ts>"
  real="$(KX python3 -I -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$dir")"
  [ "$real" = "$dir" ] && rollback_dir_ok "$real" || die "REFUSED: rollback dir $dir resolves to $real"
  KX test -d "$dir" || die "rollback dir $dir does not exist"
  KX test -f "$dir/manifest.txt" || die "no manifest in $dir"
  KX cat "$dir/manifest.txt" >| "$WORK/rm-manifest.txt"
  while read -r kind name; do
    [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] && [ "$name" != . ] && [ "$name" != .. ] || die "REFUSED: manifest entry '$name' is not a plain dir name"
    case "$kind" in
      www) KX test -e "$WWW/$name" && { log "ROLLBACK remove: $WWW/$name exists, not overwriting"; continue; }; KX mv "$dir/www/$name" "$WWW/$name"; log "ROLLBACK remove: $name back" ;;
      cc)  KX test -e "$CC/$name" && { log "ROLLBACK remove: $CC/$name exists, not overwriting"; continue; }; KX mv "$dir/cc/$name" "$CC/$name"; RM_MOVED_INT=1; log "ROLLBACK remove: $name back" ;;
    esac
  done < "$WORK/rm-manifest.txt"
  KX cat "$dir/resources.jsonl" >| "$WORK/rm-res.jsonl" || true
  while read -r r; do
    [ -n "$r" ] || continue
    ws "[$(jq -c '{type:"lovelace/resources/create",res_type:.type,url:.url}' <<<"$r")]" >/dev/null && log "ROLLBACK remove: resource $(jq -r .url <<<"$r") recreated"
  done < "$WORK/rm-res.jsonl"
  if [ "$RM_MOVED_INT" = 1 ]; then restart_guard; restart_ha || true; gate_running || log "ROLLBACK remove: RUNNING gate failed"; fi
  log "RESULT remove ROLLED-BACK from $dir"
}
remove_rollback() { [ -n "$RM_DIR" ] && remove_rollback_dir "$RM_DIR"; }
run_remove() {
  if [ -n "$RM_ROLLBACK_DIR" ]; then
    [ "$DRY" = 1 ] && die "--rollback has no dry-run"
    ha_preflight; remove_rollback_dir "$RM_ROLLBACK_DIR"; return 0
  fi
  window_guard; ha_preflight
  local d n res all v view els r
  # preconditions: 0 usage in every lovelace dashboard (incl. default), 0 config entries, 0 entities, no YAML key
  all="$(ws1 '{"type":"lovelace/dashboards/list"}' | jq -c '[.result[].url_path]')"
  log "dashboards: $(jq -r 'join(" ")' <<<"$all") + default"
  : >| "$WORK/lv-all.txt"
  for d in $(jq -r '.[]' <<<"$all") ""; do
    if [ -n "$d" ]; then r="$(ws1 "{\"type\":\"lovelace/config\",\"url_path\":\"$d\"}" || true)"; else r="$(ws1 '{"type":"lovelace/config"}' || true)"; fi
    if [ "$(jq -r .success <<<"$r")" = true ]; then jq -c .result <<<"$r" >> "$WORK/lv-all.txt"
    else log "  dashboard '${d:-default}': $(jq -r '.error.code' <<<"$r") (auto-generated/none)"; fi
  done
  n="$(grep -c -i -E "$RM_CARD_PATTERN" "$WORK/lv-all.txt" || true)"; log "precondition: dashboard configs mentioning removed cards: $n"; [ "$n" = 0 ] || die "a removed card is in use"
  for d in "${RM_INTEGRATIONS[@]}"; do
    n="$(ws1 "{\"type\":\"config_entries/get\",\"domain\":\"$d\"}" | jq '.result|length')"; log "precondition: $d config entries: $n"; [ "$n" = 0 ] || die "$d has config entries"
    n="$(reg_all | jq --arg d "$d" '[.result[]|select(.platform==$d)]|length')"; log "precondition: $d entities: $n"; [ "$n" = 0 ] || die "$d has entities"
    n="$(KX python3 -I -c 'import glob,re,sys;print(sum(1 for f in glob.glob("/config/*.yaml") if re.search(r"(?m)^"+re.escape(sys.argv[1])+r":",open(f,errors="replace").read())))' "$d")"; log "precondition: $d top-level YAML keys: $n"; [ "$n" = 0 ] || die "$d configured in YAML"
    KX test -d "$CC/$d" || die "$CC/$d missing"
  done
  : >| "$WORK/rm-res.jsonl"
  for d in "${RM_CARDS[@]}"; do
    KX test -d "$WWW/$d" || die "$WWW/$d missing"
    res="$(resources | jq -c --arg p "/local/community/$d/" '[.[]|select(.url|startswith($p))]')"
    log "[$d] resources: $(jq -c . <<<"$res")"
    jq -c '.[]' <<<"$res" >> "$WORK/rm-res.jsonl"
  done
  local et; et="$(err_total)"; log "ERROR lines in current log: total $et; removed names: $(err_count "$RM_CARD_PATTERN|$(IFS='|'; echo "${RM_INTEGRATIONS[*]}")")"
  if [ "$DRY" = 1 ]; then
    for d in "${RM_CARDS[@]}"; do log "DRY: would mv $WWW/$d -> $TRASH_ROOT/$RUN_TS/www/$d"; done
    for d in "${RM_INTEGRATIONS[@]}"; do log "DRY: would mv $CC/$d -> $TRASH_ROOT/$RUN_TS/cc/$d"; done
    log "DRY: would delete $(wc -l < "$WORK/rm-res.jsonl" | tr -d ' ') lovelace resources; restart: $([ "$DEFER_RESTART" = 1 ] && echo deferred to b1 || echo yes)"
    log "canary: the removed resources blocked in a headless browser -> dashboards must stay clean"
    local BL=(); for d in "${RM_CARDS[@]}"; do BL+=(--block-url="**/local/community/$d/**"); done
    for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
      # shellcheck disable=SC2046
      kv canary "$view" --check-no-card-errors "${BL[@]}" $(view_elements_args "$els") || die "canary failed on $view"
    done
    selftest_traps
    log "RESULT remove dry-run=PASS"; return 0
  fi
  [ "$DEFER_RESTART" = 1 ] || restart_guard
  RM_DIR="$TRASH_ROOT/$RUN_TS"; KX mkdir -p "$RM_DIR/www" "$RM_DIR/cc"
  KXI python3 -I -c 'import sys;open(sys.argv[1],"x").write(sys.stdin.read())' "$RM_DIR/resources.jsonl" < "$WORK/rm-res.jsonl"
  cp "$WORK/rm-res.jsonl" "$PRIV/remove-resources.jsonl"
  ROLLBACK_FN=remove_rollback; CHANGE_STARTED=1
  : >| "$WORK/rm-manifest.txt"
  while read -r r; do
    ws "[$(jq -c '{type:"lovelace/resources/delete",resource_id:.id}' <<<"$r")]" >/dev/null; log "resource deleted: $(jq -r .url <<<"$r")"
  done < "$WORK/rm-res.jsonl"
  for d in "${RM_CARDS[@]}"; do KX mv "$WWW/$d" "$RM_DIR/www/$d"; echo "www $d" >> "$WORK/rm-manifest.txt"; log "moved $WWW/$d -> $RM_DIR/www/$d"; done
  for d in "${RM_INTEGRATIONS[@]}"; do KX mv "$CC/$d" "$RM_DIR/cc/$d"; echo "cc $d" >> "$WORK/rm-manifest.txt"; RM_MOVED_INT=1; log "moved $CC/$d -> $RM_DIR/cc/$d"; done
  KXI python3 -I -c 'import sys;open(sys.argv[1],"x").write(sys.stdin.read())' "$RM_DIR/manifest.txt" < "$WORK/rm-manifest.txt"
  n="$(resources | jq --arg p "$RM_CARD_PATTERN" '[.[]|select(.url|test($p))]|length')"; log "resource readback: remaining matching resources $n"; [ "$n" = 0 ] || fail_and_rollback "resources still present"
  if [ "$RM_MOVED_INT" = 1 ]; then
    if [ "$DEFER_RESTART" = 1 ]; then
      KXI python3 -I -c 'import sys;open(sys.argv[1],"x").write(sys.stdin.read())' "$TRASH_ROOT/restart-pending" <<<"$RM_DIR"
      log "restart deferred: marker $TRASH_ROOT/restart-pending (next b1 run restarts and checks)"
    else
      restart_ha || fail_and_rollback "HA did not restart"; gate_running || fail_and_rollback "RUNNING gate"
      local cc; cc="$(check_config || echo error)"; log "check_config: $cc"; [ "$cc" = valid ] || fail_and_rollback "check_config $cc"
      n="$(err_count "$RM_CARD_PATTERN|$(IFS='|'; echo "${RM_INTEGRATIONS[*]}")")"; log "ERROR lines mentioning removed items since restart: $n"; [ "$n" = 0 ] || fail_and_rollback "$n ERROR lines"
    fi
  fi
  for v in "${VIEWS[@]}"; do view="${v%%|*}"; els="${v#*|}"
    # shellcheck disable=SC2046
    kv after "$view" --check-no-card-errors $(view_elements_args "$els") || fail_and_rollback "kiosk check $view"
  done
  LIVE_OK=1; CHANGE_STARTED=0
  log "NOTE marketplace still lists the removed repos (bookkeeping only). Trash: $RM_DIR (cleanup later via a reviewed script)"
  log "RESULT remove live=PASS"
}

# ================================================================================================================
# PCREMOVE: the 11 orphan powercalc config entries (22 entities), team decision 2026-11-22 18:36 (handoff 183306)
# ================================================================================================================
PC_EXPORT_DIR="$HOME/homelab-exports/2026-11-22"
PC_RAW="$PC_EXPORT_DIR/powercalc-orphans-raw.json"
PC_RAW_SHA=64f410c12599f412d46b858ac7401f2a74d72f9fdf379dd5b363529a0181373b
PC_CSV="$PC_EXPORT_DIR/powercalc-orphans-stats.csv"
PC_CSV_SHA=9b54000faaeda399df6f6e2011d545f7f4949ce71b9bb6879934ff3d664fb0d2
PC_N_ENT=22; PC_N_ENTRY=11; PC_BASE_HINT=62
PC_STATS_START="2026-01-01T00:00:00Z"
PC_DELETED=""
# pre-check: ownership, orphan status, baseline, not-loaded entries. Exit 0 GREEN, 5 RED (reasons printed as RED: ...)
PC_PRE_PY='
import json, math, sys
lst, regf, cef, stf, out = sys.argv[1:6]
want = {}
for ln in open(lst):
    e, src = ln.split()
    want[e] = src
reg = json.load(open(regf))["result"]; ce = json.load(open(cef))["result"]; states = json.load(open(stf))
byid = {r["entity_id"]: r for r in reg}; cebyid = {c["entry_id"]: c for c in ce}
stmap = {s["entity_id"]: s["state"] for s in states}
red = []
def num(v):
    try: f = float(v); return not (math.isnan(f) or math.isinf(f))
    except Exception: return False
if len(want) != int(sys.argv[6]): red.append("list has %d entities, expected %s" % (len(want), sys.argv[6]))
entries = {}
for e, src in sorted(want.items()):
    r = byid.get(e)
    if r is None: red.append("%s not in entity registry" % e); continue
    if r.get("platform") != "powercalc": red.append("%s platform %s" % (e, r.get("platform")))
    if not r.get("config_entry_id"): red.append("%s has no config entry" % e); continue
    entries.setdefault(r["config_entry_id"], []).append(e)
    if src in stmap or src in byid:
        red.append("source %s of %s exists again (state %s, registry %s)" % (src, e, src in stmap, src in byid))
if len(entries) != int(sys.argv[7]): red.append("%d distinct config entries, expected %s" % (len(entries), sys.argv[7]))
owned = {}
for r in reg:
    if r.get("config_entry_id") in entries: owned.setdefault(r["config_entry_id"], []).append(r["entity_id"])
with open(out + "/pc-entries.txt", "w") as fh:
    for eid in sorted(entries):
        c = cebyid.get(eid)
        if c is None: red.append("entry %s not returned by config_entries/get" % eid); continue
        if c.get("domain") != "powercalc": red.append("entry %s domain %s" % (eid, c.get("domain")))
        if c.get("title", "").strip().lower() == "global configuration": red.append("entry %s is the powercalc global configuration" % eid)
        extra = sorted(set(owned.get(eid, [])) - set(want))
        if extra: red.append("entry %s owns entities outside the list: %s" % (eid, " ".join(extra)))
        print("entry %s domain=%s state=%s title=%r entities=%s" % (eid, c.get("domain"), c.get("state"), c.get("title", "").strip(), ",".join(sorted(owned.get(eid, [])))))
        fh.write("%s\t%s\n" % (eid, c.get("title", "").strip()))
base = sorted(r["entity_id"] for r in reg if r.get("platform") == "powercalc" and r["entity_id"].startswith("sensor.")
              and r["entity_id"] not in want and r.get("disabled_by") is None)
nnum = 0
with open(out + "/pc-baseline-all.txt", "w") as fa, open(out + "/pc-baseline.txt", "w") as fb:
    for e in base:
        ok = num(stmap.get(e)); nnum += ok
        fa.write("%s %s\n" % (e, "numeric" if ok else "NOT-numeric(%s)" % (stmap.get(e) if stmap.get(e) in (None, "unknown", "unavailable") else "non-number")))
        if ok: fb.write(e + "\n")
print("baseline: %d of %d enabled powercalc sensors outside the list have a numeric state" % (nnum, len(base)))
with open(out + "/pc-notloaded.txt", "w") as fh:
    for c in sorted(ce, key=lambda c: c["entry_id"]):
        if c.get("state") != "loaded": fh.write("%s %s %s\n" % (c["entry_id"], c.get("domain"), c.get("state")))
for x in red: print("RED: " + x)
sys.exit(5 if red else 0)
'
# post-check: list gone, entries gone, baseline numeric, no new not-loaded entries. Exit 0 PASS, 1 FAIL
PC_EVAL_PY='
import json, math, sys
lst, ents, basef, nlf, regf, cef, stf = sys.argv[1:8]
want = [l.split()[0] for l in open(lst) if l.strip()]
eids = [l.split("\t")[0] for l in open(ents) if l.strip()]
base = [l.strip() for l in open(basef) if l.strip()]
nl0 = {l.split()[0] for l in open(nlf) if l.strip()}
reg = json.load(open(regf))["result"]; ce = json.load(open(cef))["result"]; states = json.load(open(stf))
regids = {r["entity_id"] for r in reg}; regce = {r.get("config_entry_id") for r in reg}
stmap = {s["entity_id"]: s["state"] for s in states}; ceids = {c["entry_id"] for c in ce}
def num(v):
    try: f = float(v); return not (math.isnan(f) or math.isinf(f))
    except Exception: return False
bad = 0
left_e = [e for e in want if e in regids or e in stmap]
left_c = [c for c in eids if c in ceids or c in regce]
print("  list entities still in registry/state machine: %d %s" % (len(left_e), " ".join(left_e))); bad |= bool(left_e)
print("  list config entries still present: %d %s" % (len(left_c), " ".join(left_c))); bad |= bool(left_c)
nonnum = [e for e in base if not num(stmap.get(e))]
print("  baseline sensors numeric: %d of %d%s" % (len(base) - len(nonnum), len(base), (" NOT numeric: " + " ".join(nonnum)) if nonnum else "")); bad |= bool(nonnum)
newnl = ["%s %s %s" % (c["entry_id"], c.get("domain"), c.get("state")) for c in ce if c.get("state") != "loaded" and c["entry_id"] not in nl0]
print("  new not-loaded config entries: %d %s" % (len(newnl), "; ".join(newnl))); bad |= bool(newnl)
sys.exit(1 if bad else 0)
'
pc_snapshot_now() { # fresh registry/entries/states into $WORK/pc-<tag>-*.json
  ws1 '{"type":"config/entity_registry/list"}' >| "$WORK/pc-$1-reg.json"
  ws1 '{"type":"config_entries/get"}' >| "$WORK/pc-$1-ce.json"
  api "$HA_BASE/api/states" >| "$WORK/pc-$1-states.json"
}
pc_eval() { python3 -I -c "$PC_EVAL_PY" "$WORK/pc-list.txt" "$WORK/pc-entries.txt" "$WORK/pc-baseline.txt" "$WORK/pc-notloaded.txt" \
  "$WORK/pc-$1-reg.json" "$WORK/pc-$1-ce.json" "$WORK/pc-$1-states.json"; }
# F2: canonical ownership of the delete set (entry ids, their entities, the 22 -> entry mapping, entry domain)
PC_OWN_PY='
import json, sys
lst, ents, regf, cef = sys.argv[1:5]
want = [l.split()[0] for l in open(lst) if l.strip()]
eids = [l.split("\t")[0] for l in open(ents) if l.strip()]
reg = json.load(open(regf))["result"]; ce = {c["entry_id"]: c for c in json.load(open(cef))["result"]}
byid = {r["entity_id"]: r for r in reg}
out = []
for r in reg:
    if r.get("config_entry_id") in eids: out.append("OWNS %s %s %s" % (r["config_entry_id"], r["entity_id"], r.get("platform")))
for e in want:
    r = byid.get(e); out.append("LIST %s %s" % (e, r.get("config_entry_id") if r else "MISSING"))
for i in eids:
    c = ce.get(i); out.append("ENTRY %s %s" % (i, c.get("domain") if c else "MISSING"))
print("\n".join(sorted(out)))
'
pc_owner() { python3 -I -c "$PC_OWN_PY" "$WORK/pc-list.txt" "$WORK/pc-entries.txt" "$WORK/pc-$1-reg.json" "$WORK/pc-$1-ce.json"; }
# F1/F4: copy one .storage file inside the pod (exclusive create), prove the copy byte-identical by re-read sha256
PC_COPY_PY='
import hashlib, json, sys
src, dst = sys.argv[1:3]
b = open(src, "rb").read(); json.loads(b)
with open(dst, "xb") as fh: fh.write(b)
h1 = hashlib.sha256(b).hexdigest(); h2 = hashlib.sha256(open(dst, "rb").read()).hexdigest()
if h1 != h2: sys.exit("copy differs")
print(h1, len(b))
'
pc_rollback() { # deleted config entries cannot be put back while HA runs: print the manual restore
  log "ROLLBACK pcremove: deleted so far:${PC_DELETED:- none}"
  cat <<EOF
==== PCREMOVE RESTORE (manual, owner of the night run) ====
Rollback material: pod $PC_BK/ (core.config_entries + core.entity_registry + core.device_registry, pre-delete;
sha256 values in private $PRIV/pod-backup-sha256.txt), private $PRIV/pc-entries-full.json + pc-entries-get.json
(powercalc only), snapshot $SNAP.
Never write .storage while HA runs (HA rewrites it on shutdown):
  cd $REPO && eval "\$(mise env -s bash)"
  flux -n $NS suspend helmrelease home-assistant
  kubectl -n $NS scale $DEPLOY --replicas=0
  # debug pod mounting PVC $PVC_NAME at /config, then inside it:
  #   mv /config/.storage/core.config_entries /config/.storage/core.config_entries.after-pcremove-$RUN_TS
  #   mv /config/.storage/core.entity_registry /config/.storage/core.entity_registry.after-pcremove-$RUN_TS
  #   mv /config/.storage/core.device_registry /config/.storage/core.device_registry.after-pcremove-$RUN_TS
  #   cp -a $PC_BK/core.config_entries $PC_BK/core.entity_registry $PC_BK/core.device_registry /config/.storage/
  #   (check: sha256sum of the three equals $PRIV/pod-backup-sha256.txt)
  kubectl -n $NS scale $DEPLOY --replicas=1 ; flux -n $NS resume helmrelease home-assistant
  # gate: /api/config 200 + RUNNING; the 11 entries loaded; baseline sensors numeric
EOF
  log "RESULT pcremove live=FAIL (manual restore above; nothing auto-restored)"
}
pc_recheck_owner() { # F2: fresh registry + entries must give exactly the recorded ownership set, else RED
  ws1 '{"type":"config/entity_registry/list"}' >| "$WORK/pc-own2-reg.json"
  ws1 '{"type":"config_entries/get"}' >| "$WORK/pc-own2-ce.json"
  pc_owner own2 >| "$WORK/pc-own-now.txt"
  if cmp -s "$WORK/pc-own-pre.txt" "$WORK/pc-own-now.txt"; then
    log "F2 ownership re-check: identical to the pre-check set (sha256 $(sha "$WORK/pc-own-now.txt"))"
  else
    diff "$WORK/pc-own-pre.txt" "$WORK/pc-own-now.txt" | sed 's/^/  RED: ownership drift /' || true
    log "VERDICT RED: ownership changed since the pre-check - nothing deleted"; log "RESULT pcremove $MODE=RED"; exit 1
  fi
}
run_pcremove() {
  window_guard; ha_preflight
  local got n e id title rows p
  # 1. inputs: pinned export (read only), hashes must match the team-decision files
  for p in "$PC_RAW|$PC_RAW_SHA" "$PC_CSV|$PC_CSV_SHA"; do
    got="$(sha "${p%%|*}")"; [ "$got" = "${p#*|}" ] || die "export ${p%%|*} sha256 $got != pinned ${p#*|}"
    log "export $(basename "${p%%|*}") sha256 OK $got"
  done
  jq -r '.entities|to_entries[]|"\(.key) \(.value.source_entity)"' "$PC_RAW" | sort >| "$WORK/pc-list.txt"
  n="$(wc -l < "$WORK/pc-list.txt" | tr -d ' ')"; log "list: $n entities from the export (expected $PC_N_ENT)"
  sed 's/^/  [list] /' "$WORK/pc-list.txt"
  pc_snapshot_now pre
  python3 -I -c "$PC_PRE_PY" "$WORK/pc-list.txt" "$WORK/pc-pre-reg.json" "$WORK/pc-pre-ce.json" "$WORK/pc-pre-states.json" "$WORK" \
    "$PC_N_ENT" "$PC_N_ENTRY" >| "$WORK/pc-pre.txt" && PC_PRE_RC=0 || PC_PRE_RC=$?
  sed 's/^/  [pre] /' "$WORK/pc-pre.txt"
  # statistics: hour + 5minute since 2026-01-01 must be empty for all 22
  local ids; ids="$(cut -d' ' -f1 "$WORK/pc-list.txt" | jq -R . | jq -s -c .)"
  local stat_red=0
  for p in hour 5minute; do
    got="$(ws1 "{\"type\":\"recorder/statistics_during_period\",\"start_time\":\"$PC_STATS_START\",\"statistic_ids\":$ids,\"period\":\"$p\"}")"
    [ "$(jq -r .success <<<"$got")" = true ] || die "statistics_during_period $p failed: $(jq -c .error <<<"$got")"
    rows="$(jq '[.result[]?|length]|add // 0' <<<"$got")"
    log "statistics_during_period period=$p since $PC_STATS_START: $rows rows ($(jq '.result|length' <<<"$got") ids with data)"
    [ "$rows" = 0 ] || { stat_red=1; jq -r '.result|to_entries[]|"  RED: statistics \(.key) \(.value|length) rows"' <<<"$got"; }
  done
  # baseline (write-once: this evidence file)
  log "baseline list (enabled powercalc sensors outside the 22; Larry expects $PC_BASE_HINT of $PC_BASE_HINT numeric):"
  sed 's/^/  [baseline] /' "$WORK/pc-baseline-all.txt"
  n="$(wc -l < "$WORK/pc-baseline.txt" | tr -d ' ')"
  [ "$n" = "$PC_BASE_HINT" ] && log "baseline numeric = $n (matches expectation)" || log "NOTE baseline numeric = $n != expected $PC_BASE_HINT: readback compares to the measured $n"
  log "not-loaded config entries before (all domains): $(wc -l < "$WORK/pc-notloaded.txt" | tr -d ' ')"
  sed 's/^/  [not-loaded before] /' "$WORK/pc-notloaded.txt"
  # informational: references to the 11 entries / 22 entities elsewhere (other config entries, YAML, dashboards)
  KX python3 -I -c '
import json, glob, re, sys
ids = sys.argv[1].split(","); ents = sys.argv[2].split(",")
def hits(t, xs): return [x for x in xs if re.search(r"(?<![\w.])" + re.escape(x) + r"(?![\w])", t)]   # exact token, not calcpwr_2 in calcpwr_20
d = json.load(open("/config/.storage/core.config_entries"))["data"]["entries"]
for e in d:
    if e["entry_id"] in ids: continue
    blob = json.dumps([e.get("data"), e.get("options")])
    h = hits(blob, ids + ents)
    if h: print("other entry %s (%s) references: %s" % (e["entry_id"][:8], e["domain"], " ".join(h)))
for f in sorted(glob.glob("/config/*.yaml")) + sorted(glob.glob("/config/.storage/lovelace*")):
    t = open(f, errors="replace").read(); h = hits(t, ents)
    if h: print("file %s references: %s" % (f, " ".join(h)))
print("reference scan done")
' "$(cut -f1 "$WORK/pc-entries.txt" | paste -sd, -)" "$(cut -d' ' -f1 "$WORK/pc-list.txt" | paste -sd, -)" | sed 's/^/  [refs, informational] /'
  # rollback material that needs no PVC write: entries as listed + full entries (data/options) -> private dir
  ( umask 077
    jq -c --rawfile l "$WORK/pc-entries.txt" '($l|split("\n")|map(split("\t")[0])|map(select(length>0))) as $ids|[.result[]|select(.entry_id as $x|$ids|index($x))]' \
      "$WORK/pc-pre-ce.json" > "$PRIV/pc-entries-get.json"
    KX python3 -I -c 'import json,sys;ids=set(sys.argv[1].split(","));d=json.load(open("/config/.storage/core.config_entries"));print(json.dumps([e for e in d["data"]["entries"] if e["entry_id"] in ids]))' \
      "$(cut -f1 "$WORK/pc-entries.txt" | paste -sd, -)" > "$PRIV/pc-entries-full.json" )
  log "private rollback material: pc-entries-get.json ($(jq length "$PRIV/pc-entries-get.json") entries) pc-entries-full.json ($(jq length "$PRIV/pc-entries-full.json") entries) in $PRIV"
  [ "$(jq length "$PRIV/pc-entries-full.json")" = "$PC_N_ENTRY" ] || PC_PRE_RC=5
  if [ "$PC_PRE_RC" != 0 ] || [ "$stat_red" != 0 ]; then
    log "VERDICT RED: pre-check failed (see RED lines) - nothing changed"; log "RESULT pcremove $MODE=RED"; exit 1
  fi
  log "pre-check GREEN: $PC_N_ENT entities, $PC_N_ENTRY powercalc entries, sources absent, 0 statistics rows, no foreign entities"
  pc_owner pre >| "$WORK/pc-own-pre.txt"
  log "ownership set recorded: $(grep -c '^OWNS ' "$WORK/pc-own-pre.txt") owned entities, $(grep -c '^ENTRY ' "$WORK/pc-own-pre.txt") entries, sha256 $(sha "$WORK/pc-own-pre.txt")"
  # gate self-test: unchanged state must FAIL, synthetic success must PASS, synthetic baseline drop must FAIL
  if pc_eval pre >/dev/null; then die "gate self-test: unchanged state PASSED (gate blind)"; else log "gate self-test: unchanged state FAIL (as required)"; fi
  jq -c --rawfile l "$WORK/pc-list.txt" --rawfile c "$WORK/pc-entries.txt" '
    ($l|split("\n")|map(split(" ")[0])) as $e | ($c|split("\n")|map(split("\t")[0])) as $ids
    | .result |= map(select((.entity_id as $x|$e|index($x)|not) and (.config_entry_id as $y|$ids|index($y)|not)))' "$WORK/pc-pre-reg.json" >| "$WORK/pc-syn-reg.json"
  jq -c --rawfile c "$WORK/pc-entries.txt" '($c|split("\n")|map(split("\t")[0])) as $ids|.result |= map(select(.entry_id as $y|$ids|index($y)|not))' "$WORK/pc-pre-ce.json" >| "$WORK/pc-syn-ce.json"
  jq -c --rawfile l "$WORK/pc-list.txt" '($l|split("\n")|map(split(" ")[0])) as $e|map(select(.entity_id as $x|$e|index($x)|not))' "$WORK/pc-pre-states.json" >| "$WORK/pc-syn-states.json"
  if pc_eval syn >| "$WORK/pc-syn.txt"; then log "gate self-test: synthetic success PASS (as required)"; else cat "$WORK/pc-syn.txt"; die "gate self-test: synthetic success FAILED"; fi
  e="$(head -1 "$WORK/pc-baseline.txt")"
  for p in reg ce; do cp "$WORK/pc-syn-$p.json" "$WORK/pc-syn2-$p.json"; done
  jq -c --arg e "$e" 'map(if .entity_id==$e then .state="unavailable" else . end)' "$WORK/pc-syn-states.json" >| "$WORK/pc-syn2-states.json"
  if pc_eval syn2 >/dev/null; then die "gate self-test: synthetic baseline drop PASSED (gate blind)"; else log "gate self-test: one baseline sensor unavailable FAIL (as required)"; fi
  pc_owner syn >| "$WORK/pc-own-syn.txt"
  if cmp -s "$WORK/pc-own-pre.txt" "$WORK/pc-own-syn.txt"; then die "F2 self-test: changed ownership compared equal (check blind)"; else log "F2 self-test: changed ownership detected (as required)"; fi
  snapshot
  PC_BK="/config/.storage-backup-chg010-pc-$RUN_TS"
  if [ "$DRY" = 1 ]; then
    log "DRY: would mkdir $PC_BK and copy core.config_entries + core.entity_registry + core.device_registry into it (in pod only; sha256 values to $PRIV/pod-backup-sha256.txt)"
    pc_recheck_owner
    while IFS=$'\t' read -r id title; do log "DRY: would DELETE /api/config/config_entries/entry/$id ($title), then sleep 2"; done < "$WORK/pc-entries.txt"
    selftest_traps
    log "VERDICT GREEN (dry-run): no PVC write, no HA write"; log "RESULT pcremove dry-run=PASS"; return 0
  fi
  # ---- live: backup in the pod only (F1: no local plaintext copy of .storage); local file keeps the sha256 values
  KX mkdir "$PC_BK"
  for p in core.config_entries core.entity_registry core.device_registry; do
    got="$(KX python3 -I -c "$PC_COPY_PY" "/config/.storage/$p" "$PC_BK/$p")" || die "backup $p failed"
    [ "$(KX sha256sum "$PC_BK/$p" | cut -d' ' -f1)" = "${got%% *}" ] || die "backup $p: sha256sum re-check differs"
    ( umask 077; echo "${got%% *}  $PC_BK/$p" >> "$PRIV/pod-backup-sha256.txt" )
    log "backup $p -> $PC_BK/$p sha256 ${got%% *} (${got#* } bytes, verified by re-read)"
  done
  chmod 700 "$PRIV_ROOT" "$PRIV"
  # F2: re-resolve ownership after the snapshot wait, right before the first delete
  pc_recheck_owner
  ROLLBACK_FN=pc_rollback; CHANGE_STARTED=1
  while IFS=$'\t' read -r id title; do
    got="$(api -X DELETE --max-time 60 "$HA_BASE/api/config/config_entries/entry/$id")" || fail_and_rollback "DELETE $id ($title) failed - stopped"
    PC_DELETED="$PC_DELETED $id"
    log "deleted $id ($title): $(jq -c . <<<"$got")"
    sleep 2
  done < "$WORK/pc-entries.txt"
  # ---- readback
  gate_running || fail_and_rollback "/api/config not 200+RUNNING"
  sleep 5; pc_snapshot_now post
  if pc_eval post >| "$WORK/pc-post.txt"; then cat "$WORK/pc-post.txt"
  else
    cat "$WORK/pc-post.txt"; log "readback not clean - one re-check after 60 s"; sleep 60
    pc_snapshot_now post2
    pc_eval post2 >| "$WORK/pc-post2.txt" && cat "$WORK/pc-post2.txt" || { cat "$WORK/pc-post2.txt"; fail_and_rollback "readback after 60 s re-check"; }
  fi
  [ "$(jq -r .state <<<"$(api "$HA_BASE/api/config")")" = RUNNING ] || fail_and_rollback "HA not RUNNING after delete"
  LIVE_OK=1; CHANGE_STARTED=0
  log "RESULT pcremove live=PASS (backup $PC_BK + $PRIV, snapshot $SNAP)"
}

# ================================================================================================================
# SELFTEST (v6): offline proof of the F3/F4/F5/F6/F10 guards. Every HA / pod / network helper is a stub that aborts.
# ================================================================================================================
ST_N=0; ST_BAD=0
st_ok()  { ST_N=$((ST_N + 1)); log "GUARDSELFTEST ok: $*"; }
st_bad() { ST_N=$((ST_N + 1)); ST_BAD=$((ST_BAD + 1)); log "GUARDSELFTEST MISMATCH: $*"; }
expect_refused() { # expect_refused <desc> <batch> <cmd...>: the command must die with REFUSED
  local desc="$1" b="$2" out; shift 2
  out="$( (BATCH="$b"; "$@") 2>&1 )" && { st_bad "$desc -> allowed (want REFUSED)"; return 0; }
  case "$out" in *REFUSED*) st_ok "$desc -> REFUSED" ;; *) st_bad "$desc -> failed without REFUSED: $(echo "$out" | tail -1)" ;; esac
}
expect_allowed() {
  local desc="$1" b="$2" out; shift 2
  if out="$( (BATCH="$b"; "$@") 2>&1 )"; then st_ok "$desc -> allowed"; else st_bad "$desc -> $(echo "$out" | tail -1) (want allowed)"; fi
}
expect_rc() { # expect_rc <desc> <want rc> <cmd...>
  local desc="$1" want="$2" rc=0; shift 2
  "$@" >/dev/null 2>&1 || rc=$?
  [ "$rc" = "$want" ] && st_ok "$desc -> rc=$rc" || st_bad "$desc -> rc=$rc (want $want)"
}
truthy() { "$@" && echo yes || echo no; }
run_selftest() {
  local CURL_BIN; CURL_BIN="$(type -P curl)"   # the real binary, resolved before the stub below
  # stubs: anything that could reach HA, the pod, the cluster or the network aborts the self-test
  touched() { echo "SELFTEST TOUCHED $1 - aborting" >&2; kill -TERM "$MAIN_PID"; exit 99; }
  tok() { touched tok; }; KX() { touched kubectl; }; KXI() { touched kubectl; }; KC() { touched kubectl; }
  curl() { touched curl; }; gh() { touched gh; }; kv() { touched kiosk-verify; }
  # synthetic entity registry: a UPS plug renamed by a user, an id with the IEEE in another notation, the B5 device
  cat >| "$WORK/reg-all.json" <<'JSON'
{"success":true,"result":[
 {"entity_id":"update.0xa4c138909e11e8e9","device_id":"dev-ups-1","platform":"mqtt","unique_id":"0xa4c138909e11e8e9_update_zigbee2mqtt"},
 {"entity_id":"update.0xa4c138bdc1d57e65","device_id":"dev-ups-2","platform":"mqtt","unique_id":"0xa4c138bdc1d57e65_update_zigbee2mqtt"},
 {"entity_id":"update.ups_plug_renamed","device_id":"dev-ups-1","platform":"mqtt","unique_id":"renamed-same-device"},
 {"entity_id":"update.stekker_kast","device_id":"dev-other","platform":"mqtt","unique_id":"0xA4C1:38BD:C1D5:7E65_update"},
 {"entity_id":"update.0xa4c138935509f13a","device_id":"dev-b5","platform":"mqtt","unique_id":"0xa4c138935509f13a_update_zigbee2mqtt"},
 {"entity_id":"update.sonos_keuken_firmware","device_id":"dev-k","platform":"shelly","unique_id":"shelly-keuken-fw"}]}
JSON
  log "--- F4 UPS refusal: case-insensitive + IEEE notations + registry binding"
  local x
  for x in update.0xa4c138909e11e8e9 UPDATE.0XA4C138909E11E8E9 Update.0xA4c138BDC1d57E65 "sensor.a4:c1:38:90:9e:11:e8:e9" "A4-C1-38-BD-C1-D5-7E-65"; do
    [ "$(truthy is_ups "$x")" = yes ] && st_ok "is_ups '$x' = yes" || st_bad "is_ups '$x' = no (want yes)"
  done
  for x in "$B5_ENTITY" update.sonos_keuken_firmware update.a4c13893; do
    [ "$(truthy is_ups "$x")" = no ] && st_ok "is_ups '$x' = no" || st_bad "is_ups '$x' = yes (want no)"
  done
  [ "$(truthy ieee_hit "$B5_ENTITY" "$B5_IEEE")" = yes ] && st_ok "B5 entity carries B5 IEEE" || st_bad "B5 IEEE binding"
  expect_refused "b5 install UPS upper-case id"           b5 svc update install UPDATE.0XA4C138909E11E8E9
  expect_refused "b5 install UPS plug renamed (same device)" b5 svc update install update.ups_plug_renamed
  expect_refused "b5 install IEEE in unique_id (other notation)" b5 svc update install update.stekker_kast
  expect_refused "b5 install beta channel"                b5 svc update install update.sonos_keuken_beta_firmware
  expect_allowed "b5 install B5 entity (dry)"             b5 svc update install "$B5_ENTITY"
  expect_allowed "b4 install shelly (dry)"                b4 svc update install update.sonos_keuken_firmware
  expect_refused "install outside b4/b5"                  skip svc update install update.sonos_keuken_firmware
  log "--- F5 one guard for svc / restart / WS skip / lovelace writes"
  expect_refused "herstarten button"                      b3 svc button press button.sonos_keuken_herstarten
  expect_refused "HERSTARTEN button upper-case"           b3 svc button press BUTTON.SONOS_KEUKEN_HERSTARTEN
  expect_refused "other button"                           b3 svc button press button.some_other
  expect_refused "tablet button outside b3"               b4 svc button press "$TABLET_BUTTON"
  expect_allowed "tablet button in b3 (dry)"              b3 svc button press "$TABLET_BUTTON"
  expect_refused "switch write outside b4/b5"             b3 svc switch turn_on switch.sonos_keuken
  expect_refused "switch write on UPS IEEE"               b4 svc switch turn_off switch.0xa4c138909e11e8e9
  expect_refused "unlisted service"                       b4 svc homeassistant reload_all ""
  expect_allowed "restart in b1"                          b1 guard_call homeassistant restart ""
  expect_allowed "restart in remove"                      remove guard_call homeassistant restart ""
  expect_refused "restart in b3"                          b3 guard_call homeassistant restart ""
  expect_refused "restart in b4"                          b4 guard_call homeassistant restart ""
  expect_refused "restart with a target"                  b1 guard_call homeassistant restart update.x
  expect_refused "restart_ha() in b4 (guard before POST)" b4 restart_ha
  expect_allowed "WS skip UPS plug in skip"               skip ws_guard '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":"update.0xa4c138909e11e8e9"}}]'
  expect_allowed "WS skip powercalc in skip"              skip ws_guard '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":"update.powercalc_update"}}]'
  expect_refused "WS skip not in SKIP_ENTITIES"           skip ws_guard '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":"update.sonos_keuken_firmware"}}]'
  expect_refused "WS skip outside skip batch"             b4   ws_guard '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":"update.0xa4c138909e11e8e9"}}]'
  expect_refused "WS install UPS via call_service"        b5   ws_guard '[{"type":"call_service","domain":"update","service":"install","target":{"entity_id":"update.0xA4C138909E11E8E9"}}]'
  expect_refused "WS call with two targets"               skip ws_guard '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":["update.powercalc_update","update.flightradar24_update"]}}]'
  expect_refused "WS call with service_data"              skip ws_guard '[{"type":"call_service","domain":"update","service":"skip","service_data":{"x":1},"target":{"entity_id":"update.powercalc_update"}}]'
  expect_refused "WS herstarten press"                    b3   ws_guard '[{"type":"call_service","domain":"button","service":"press","target":{"entity_id":"button.sonos_keuken_herstarten"}}]'
  expect_refused "WS unknown type (entry delete)"         pcremove ws_guard '[{"type":"config_entries/delete","entry_id":"x"}]'
  expect_refused "WS not an array"                        b3   ws_guard '{"type":"lovelace/config"}'
  expect_allowed "WS read types in b4"                    b4   ws_guard '[{"type":"lovelace/config","url_path":"dashboard-keuken"},{"type":"config/entity_registry/list"},{"type":"config_entries/get","domain":"x"},{"type":"lovelace/resources"},{"type":"lovelace/dashboards/list"},{"type":"recorder/statistics_during_period"}]'
  expect_allowed "WS save keuken in b3 (config names a herstarten entity)" b3 ws_guard '[{"type":"lovelace/config/save","url_path":"dashboard-keuken","config":{"views":[{"cards":[{"entity":"button.sonos_keuken_herstarten"}]}]}}]'
  expect_allowed "WS save tsv in b3"                      b3   ws_guard '[{"type":"lovelace/config/save","url_path":"dashboard-tsv","config":{}}]'
  expect_refused "WS save other dashboard"                b3   ws_guard '[{"type":"lovelace/config/save","url_path":"dashboard-energie","config":{}}]'
  expect_refused "WS save default dashboard"              b3   ws_guard '[{"type":"lovelace/config/save","config":{}}]'
  expect_refused "WS save outside b3"                     b2   ws_guard '[{"type":"lovelace/config/save","url_path":"dashboard-keuken","config":{}}]'
  expect_allowed "WS resource update /local/community in b2" b2 ws_guard '[{"type":"lovelace/resources/update","resource_id":"1","res_type":"module","url":"/local/community/x/x.js?v=1"}]'
  expect_refused "WS resource update other url"           b2   ws_guard '[{"type":"lovelace/resources/update","resource_id":"1","res_type":"module","url":"https://cdn.example/x.js"}]'
  expect_refused "WS resource update in b4"               b4   ws_guard '[{"type":"lovelace/resources/update","resource_id":"1","res_type":"module","url":"/local/community/x/x.js"}]'
  expect_allowed "WS resource delete in remove"           remove ws_guard '[{"type":"lovelace/resources/delete","resource_id":"1"}]'
  expect_refused "WS resource delete in b3"               b3   ws_guard '[{"type":"lovelace/resources/delete","resource_id":"1"}]'
  expect_refused "ws() itself guards before the token"    b4   ws '[{"type":"lovelace/config/save","url_path":"dashboard-keuken","config":{}}]'
  expect_refused "ws_write() guards in dry-run too"       b4   ws_write '[{"type":"call_service","domain":"update","service":"skip","target":{"entity_id":"update.powercalc_update"}}]'
  log "--- F3 owner token only over verified TLS"
  local n a b
  n="$(grep -c -E '^[^#]*curl[^#]*[[:space:]](-k|--insecure)([[:space:]]|$)' "$SELF" || true)"; [ "$n" = 0 ] && st_ok "no curl -k/--insecure in script" || st_bad "$n curl -k/--insecure lines"
  n="$(grep -c -E '^[^#]*http://172\.16\.' "$SELF" || true)"; [ "$n" = 0 ] && st_ok "no http://172.16.x URL in code" || st_bad "$n http://172.16 lines"
  case "$HA_BASE" in https://*) st_ok "HA_BASE is $HA_BASE" ;; *) st_bad "HA_BASE $HA_BASE" ;; esac
  n="$(grep -E '^[^#]*Authorization: Bearer' "$SELF" | grep -c -v -F 'TLS_ONLY' || true)"
  [ "$n" = 0 ] && st_ok "every Authorization-header line also carries TLS_ONLY" || st_bad "$n token line(s) without TLS_ONLY"
  expect_rc "api() refuses an http:// URL before connecting (curl --proto =https)" 1 "$CURL_BIN" -sS "${TLS_ONLY[@]}" --max-time 2 http://127.0.0.1:9/
  # children only ever get the offline `selftest` batch: if a check were missing they still touch nothing
  expect_rc "script refuses HA_BASE=http:// at start (child, offline batch)" 2 env HA_BASE=http://127.0.0.1:9 /bin/bash "$SELF" selftest
  log "--- F10 remove --rollback dir"
  for x in /config/.trash-chg-2026-11-22-010/20261123T014455Z-51608 /config/.trash-chg-2026-11-22-010/20261204T020000Z-1; do
    [ "$(truthy rollback_dir_ok "$x")" = yes ] && st_ok "rollback dir '$x' accepted" || st_bad "rollback dir '$x' refused (want accepted)"
  done
  for x in /config/custom_components /config/.trash-chg-2026-11-22-010 /config/.trash-chg-2026-11-22-010/ \
           /config/.trash-chg-2026-11-22-010/../custom_components "/config/.trash-chg-2026-11-22-010/20261123T014455Z-51608/../../x" \
           /config/.trash-chg-2026-11-22-010/20261123T014455Z-51608/ config/.trash-chg-2026-11-22-010/20261123T014455Z-51608 \
           "/config/.trash-chg-2026-11-22-010/20261123T014455Z-51608
/etc" /config/.trash-chg-2026-11-21-001/20261123T014455Z-51608; do
    [ "$(truthy rollback_dir_ok "$x")" = no ] && st_ok "rollback dir '$(printf '%s' "$x" | tr '\n' '|')' refused" || st_bad "rollback dir '$x' accepted (want refused)"
  done
  expect_rc "--rollback with a non-remove batch refused (child, offline batch)" 2 /bin/bash "$SELF" selftest --rollback /config/.trash-chg-2026-11-22-010/20261123T014455Z-51608
  a="$(grep -n -F 'rollback_dir_ok "$RM_ROLLBACK_DIR" ||' "$SELF" | head -1 | cut -d: -f1 || true)"; b="$(grep -n -E '^MAIN_PID=' "$SELF" | head -1 | cut -d: -f1 || true)"
  [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ] && st_ok "--rollback dir is checked at arg parse, before any side effect (line $a < $b)" || st_bad "--rollback arg-parse check missing/late ($a vs $b)"
  log "--- F6 b3 save-ack race: the served config decides (no fixed sleep)"
  printf '%s' '{"views":[{"cards":[{"type":"a","x":1}]}],"title":"k"}' >| "$PRIV/lovelace-dashboard-keuken.before.json"
  printf '%s' '{"views":[{"cards":[{"type":"b","x":2}]}],"title":"k"}' >| "$PRIV/lovelace-dashboard-keuken.after.json"
  printf '%s' '{"title":"k","views":[{"cards":[{"x":2,"type":"b"}]}]}' >| "$WORK/served-after.json"
  printf '%s' '{"title":"k","views":[{"cards":[{"x":1,"type":"a"}]}]}' >| "$WORK/served-before.json"
  printf '%s' '{"title":"k","views":[]}' >| "$WORK/served-other.json"
  for x in after before other; do
    [ "$(lv_cmp "$WORK/served-$x.json" dashboard-keuken)" = "$x" ] && st_ok "lv_cmp served=$x (key order differs)" || st_bad "lv_cmp served=$x"
  done
  # ws1 stub: HA serves the old config twice (save not yet visible / ack lost), then the new one
  printf '0' >| "$WORK/ws1-calls"
  ws1() { local c; c=$(( $(cat "$WORK/ws1-calls") + 1 )); printf '%s' "$c" >| "$WORK/ws1-calls"
          if [ "$c" -le 2 ]; then f="$WORK/served-before.json"; else f="$WORK/served-after.json"; fi
          jq -c '{type:"result",success:true,result:.}' "$f"; }
  local got; got="$(lv_wait dashboard-keuken after 30)" && [ "$got" = after ] && [ "$(cat "$WORK/ws1-calls")" = 3 ] \
    && st_ok "lv_wait waits for the served config (after on poll 3)" || st_bad "lv_wait got '$got' after $(cat "$WORK/ws1-calls") polls"
  ws1() { jq -c '{type:"result",success:true,result:.}' "$WORK/served-other.json"; }
  got="$(lv_wait dashboard-keuken after 0)" && st_bad "lv_wait on a foreign config passed" || st_ok "lv_wait fails closed on a foreign config ($got)"
  ws1() { echo '{"type":"result","success":false}'; }
  [ "$(lv_state dashboard-keuken)" = unreadable ] && st_ok "lv_state on a failed read = unreadable" || st_bad "lv_state failed read"
  n="$(awk '/^run_b3\(\)/,/^}/' "$SELF" | grep -c -E 'LV_SAVED="\$LV_SAVED \$d"' || true)"
  a="$(awk '/^run_b3\(\)/,/^}/' "$SELF" | grep -n -E 'LV_SAVED="\$LV_SAVED \$d"' | head -1 | cut -d: -f1 || true)"
  b="$(awk '/^run_b3\(\)/,/^}/' "$SELF" | grep -n -E 'type:"lovelace/config/save"' | head -1 | cut -d: -f1 || true)"
  [ "$n" = 1 ] && [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ] && st_ok "b3 marks LV_SAVED before the save (line $a < $b)" || st_bad "b3 LV_SAVED order ($a vs $b)"
  [ "$(sha "$SELF")" = "$(shasum -a 256 < "$SELF" | cut -d' ' -f1)" ] && case "$SELF" in /*) true ;; *) false ;; esac \
    && st_ok "sha256 line hashes the running file by absolute path ($SELF)" || st_bad "SELF '$SELF' not absolute"
  log "--- carried self-tests (v4/v5)"
  fw_selftest
  if b4_member "${B4_ENTITIES[0]}" && ! b4_member update.bogus_firmware; then st_ok "SKIPSELFTEST member accepted, bogus refused"; else st_bad "SKIPSELFTEST"; fi
  selftest_traps
  local lb lv lw lg
  while read -r lb lv lw; do
    if ha_line_ok "$lb" "$lv"; then lg=yes; else lg=no; fi
    if [ "$lg" = "$lw" ]; then st_ok "HA line $lb on $lv: $lg"; else st_bad "HA line $lb on $lv: $lg, want $lw"; fi
  done <<'LINES'
b4 2026.12.2 yes
b4 2026.11.3 yes
b4 2027.1.0 no
b4 2026.10.4 no
b4 2026.120.1 no
b1 2026.11.3 yes
b1 2026.12.2 yes
b2 2026.12.2 yes
b3 2026.12.2 no
b5 2026.12.2 no
remove 2026.12.2 no
LINES
  local bn=1798171200 bl bw   # 2026-12-25T04:00:00Z
  while read -r bl bw; do
    if backup_fresh "$bl" "$bn"; then lg=yes; else lg=no; fi
    if [ "$lg" = "$bw" ]; then st_ok "backup $bl: $lg"; else st_bad "backup $bl: $lg, want $bw"; fi
  done <<'BK'
2026-12-24T03:51:59+00:00 yes
2026-12-23T03:51:59+00:00 no
2026-12-26T03:51:59+00:00 no
unknown no
unavailable no
BK
  if printf '%s' '{"result":{"cards":[{"type":"custom:clock-weather-card","sections":{}}]}}' | clock_cards_v3; then st_ok "clock v3 accepted"; else st_bad "clock v3 refused"; fi
  if printf '%s' '{"result":{"cards":[{"type":"custom:clock-weather-card","forecast_rows":3}]}}' | clock_cards_v3; then st_bad "clock v2 accepted"; else st_ok "clock v2 refused"; fi
  [ "$ST_BAD" = 0 ] || { log "GUARDSELFTEST FAIL: $ST_BAD of $ST_N"; log "RESULT selftest=FAIL"; exit 1; }
  log "GUARDSELFTEST PASS: $ST_N of $ST_N"; log "RESULT selftest=PASS (offline: no token, no kubectl, no network)"
}

case "$BATCH" in
  b1) run_b1 ;; b2) run_b2 ;; b3) run_b3 ;; b4) run_b4 ;; b5) run_b5 ;; skip) run_skip ;; remove) run_remove ;;
  pcremove) run_pcremove ;; selftest) run_selftest ;;
esac
trap - ERR EXIT
log "done ($(ts))"
