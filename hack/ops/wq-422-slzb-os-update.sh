#!/usr/bin/env bash
# wq-422: SLZB-OS v3.2.8 -> v3.4.7 on the Zigbee coordinator (SLZB-06P10), night window 01:00-06:00 local.
# Usage:  hack/ops/wq-422-slzb-os-update.sh --dry-run                    preflight + baseline only, no writes
#         hack/ops/wq-422-slzb-os-update.sh --go <chg-id> [--window day|night] [--confirm-owner-home]
#           --window day   (default) start 09:00-16:00 local; REQUIRES --confirm-owner-home AND the owner's
#                          HA person entity = home (entity id from a private local file, never in
#                          this repo), because a rollback without hands on the SLZB is not certain
#           --window night start 01:00-05:00 local (only once a hands-free rollback is proven)
# Flow (--go): window check -> preflight (versions, probe) -> baseline (device lines + reporting devices)
#   -> copy Z2M coordinator backup to the private backup dir -> VolSync zigbee2mqtt manual sync
#   -> watchdog runbook.z2m_watchdog = alleen-melden (old value restored by the EXIT trap)
#   -> SLZB-OS OTA (GET /api2?action=8&fwUrl=...) -> wait espRev == v3.4.7 -> check radio fw unchanged
#   -> Z2M rollout restart -> 15 min canary -> GREEN: close | RED: rollback to v3.2.8 + Z2M restart.
# Logging: one opslog line per step (actor ha-engineer). No ntfy, no HA notification: no sound.
# The ONLY device writes are the two OTA GETs (update, and on RED the downgrade). Never the "Zigbee restart"
# button (CMD_ZB_RST): it reproduces the silent-radio fault (wq-420 research).
# The rollback (downgrade to the unlisted v3.2.8 by URL) is NOT confirmed by SMLIGHT: see the chg record.
set -uo pipefail

MODE="${1:-}"; CHG="${2:-}"; WINDOW=day; OWNER_HOME=0
shift $(( $# < 2 ? $# : 2 ))
while [ $# -gt 0 ]; do
  case "$1" in
    --window) WINDOW="${2:-}"; shift 2 ;;
    --confirm-owner-home) OWNER_HOME=1; shift ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
done
SLZB="http://slzb.vdh.lan"
OS_NEW="v3.4.7";  URL_NEW="https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.4.7-ota.bin"
OS_OLD="v3.2.8";  URL_OLD="https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.2.8-ota.bin"
ZB_FW="20260311"                                  # radio firmware must NOT change in this change
NS=home-automation; DEPLOY=zigbee2mqtt
PRIV="${HOME}/backups/vdhinfra-private-20261206/ops/evidence/wq-422"
OPSLOG="${HOME}/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh"
LOKI_PORT=13122
CANARY_MIN=30                                     # canary and baseline window (Atlas 2026-12-15)
DEV_FILTER="|~ \`topic .zigbee2mqtt/0x[0-9a-f]+', payload\`"
STREAM='{namespace="home-automation", app="zigbee2mqtt"}'

eval "$(mise env -s bash 2>/dev/null)" 2>/dev/null || true
TS=$(date -u +%Y%m%dT%H%M%SZ)
log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
die() { log "RED: $*"; exit 1; }
ops() {  # ops <event> <json>
  [ "$MODE" = "--go" ] || return 0
  "$OPSLOG" change event "$CHG" "$1" --actor ha-engineer --payload-json "$2" >/dev/null 2>&1 || log "warn: opslog $1 not written"
}
slzb_param() { curl -s -m8 "$SLZB/api2?action=1&param=$1"; }

case "$MODE" in
  --dry-run) ;;
  --go) [[ "$CHG" =~ ^chg-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{3}$ ]] || die "--go needs a chg id" ;;
  *) echo "usage: $0 --dry-run | --go <chg-id> [--window day|night] [--confirm-owner-home]"; exit 2 ;;
esac

# ---------------------------------------------------------------- Loki access (port-forward, killed on exit)
kubectl -n observability port-forward svc/loki ${LOKI_PORT}:3100 >/dev/null 2>&1 & PF=$!
OLD_WD=""; WD_SET=0
cleanup() {
  if [ "$WD_SET" = 1 ]; then
    kubectl -n observability patch cm aiops-mode --type merge \
      -p "{\"data\":{\"runbook.z2m_watchdog\":\"${OLD_WD}\"}}" >/dev/null 2>&1 \
      && log "watchdog runbook.z2m_watchdog restored to ${OLD_WD}" \
      || log "RED: could not restore runbook.z2m_watchdog to ${OLD_WD}: do it by hand"
  fi
  kill "$PF" 2>/dev/null
}
trap cleanup EXIT
for _ in $(seq 1 15); do curl -s -m2 "localhost:${LOKI_PORT}/ready" | grep -q ready && break; sleep 1; done
lq() { curl -s -m30 -G "localhost:${LOKI_PORT}/loki/api/v1/query" --data-urlencode "query=$1" \
         | jq -r '.data.result[0].value[1] // "0"' 2>/dev/null; }
dev_lines()   { lq "sum(count_over_time(${STREAM} ${DEV_FILTER} [${1}m]))"; }
dev_count()   { lq "count(sum by (t) (count_over_time(${STREAM} ${DEV_FILTER} | regexp \`topic .zigbee2mqtt/(?P<t>0x[0-9a-f]+)\` [${1}m])))"; }
invalid()     { lq "sum(count_over_time(${STREAM} |= \`INVALID_PARAM\` [${1}m]))"; }

# ---------------------------------------------------------------- 0. window + preflight
H=$(TZ=Europe/Amsterdam date +%H)
H=${H#0}
if [ "$MODE" = "--go" ]; then
  case "$WINDOW" in
    day)   [ "$OWNER_HOME" = 1 ] || die "--window day needs --confirm-owner-home (rollback may need hands on the SLZB)"
           { [ "$H" -ge 9 ] && [ "$H" -lt 16 ]; } || die "outside 09:00-16:00 local day start window (now ${H}h)" ;;
    night) { [ "$H" -ge 1 ] && [ "$H" -lt 5 ]; } || die "outside 01:00-05:00 local night start window (now ${H}h)" ;;
    *)     die "--window must be day or night" ;;
  esac
fi
# Owner at home (Larry 095327, AGR-137): the owner's HA person entity must be "home" at start.
# The entity id is NOT in this public repo: it is read from a private local file. Read-only HA API.
OWNER_FILE="${OWNER_PERSON_FILE:-$HOME/.config/vdhinfra/owner-person-entity}"
HACLI="${HOME}/Code/homelab-migration/ha-cli.sh"
OWNER_ENT=$(head -1 "$OWNER_FILE" 2>/dev/null | tr -d '[:space:]')
[[ "$OWNER_ENT" =~ ^person\.[a-z0-9_]+$ ]] || die "owner person entity missing or malformed in $OWNER_FILE"
OWNER_STATE=$("$HACLI" state "$OWNER_ENT" 2>/dev/null | sed -E 's/^[^=]*= ([^ ]+).*/\1/')
OWNER_AT_HOME=no; [ "$OWNER_STATE" = home ] && OWNER_AT_HOME=yes   # never log the zone name (privacy)
log "owner at home per HA: $OWNER_AT_HOME"
if [ "$MODE" = "--go" ] && [ "$WINDOW" = day ] && [ "$OWNER_STATE" != home ]; then
  die "owner not home per HA: stop, fallback moment per the chg record"
fi
ESP=$(slzb_param espRev); ZB=$(slzb_param zbRev)
log "preflight: SLZB-OS=$ESP radio=$ZB"
[ "$ESP" = "$OS_OLD" ] || die "SLZB-OS is '$ESP', expected $OS_OLD"
[ "$ZB" = "$ZB_FW" ] || die "radio fw is '$ZB', expected $ZB_FW"
# Radio firmware auto-update must be OFF (Settings -> OTA -> "Zigbee automatic update enabled"), or the
# new OS may flash new radio firmware on its own. Read-only: the OTA settings page carries the value in
# respValuesArr response HEADER (JSON); only the "enabled" key is extracted, nothing else is printed or stored.
ZB_AUTO=$(curl -s -m10 -o /dev/null -D - "$SLZB/api2?action=0&page=7" | tr -d '\r' \
  | sed -n 's/^[Rr]esp[Vv]alues[Aa]rr: //p' | head -1 | jq -r 'if has("enabled") then (.enabled|tostring) else "missing" end' 2>/dev/null)
log "radio auto-update enabled: ${ZB_AUTO:-unreadable}"
[ "$ZB_AUTO" = "false" ] || die "SLZB 'Zigbee automatic update' is '${ZB_AUTO:-unreadable}', must be false (switch it off in the UI first)"
for u in "$URL_NEW" "$URL_OLD"; do
  curl -sfI -m15 "$u" >/dev/null || die "OTA file not reachable: $u"
done
PROBE=$(kubectl get --raw "/api/v1/namespaces/observability/services/prometheus-operated:9090/proxy/api/v1/query?query=min_over_time(probe_success%7Btarget_friendly%3D%22slzb-06%22%7D%5B15m%5D)" 2>/dev/null \
        | jq -r '.data.result[0].value[1] // "?"')
[ "$PROBE" = "1" ] || die "blackbox probe slzb-06 not green for 15 min ($PROBE)"
B_LINES=$(dev_lines $CANARY_MIN); B_DEV=$(dev_count $CANARY_MIN)
log "baseline: device lines ${CANARY_MIN}m=$B_LINES, reporting devices ${CANARY_MIN}m=$B_DEV"
[ "${B_LINES%.*}" -ge 200 ] || die "baseline already low ($B_LINES lines/${CANARY_MIN}m): radio silent? fix first, do not update"
if [ "$MODE" = "--dry-run" ]; then log "RESULT dry-run GREEN (no writes)"; exit 0; fi
ops executed "{\"step\":\"preflight\",\"os\":\"$ESP\",\"radio\":\"$ZB\",\"probe\":1,\"window\":\"$WINDOW\",\"owner_home_confirmed\":$OWNER_HOME,\"baseline_lines_30m\":$B_LINES,\"baseline_devices_30m\":$B_DEV}"

# ---------------------------------------------------------------- 1. backups
install -d -m 700 "$PRIV"
kubectl -n $NS exec deploy/$DEPLOY -c app -- cat /config/coordinator_backup.json > "$PRIV/coordinator_backup-$TS.json" \
  && chmod 600 "$PRIV/coordinator_backup-$TS.json" || die "coordinator backup copy failed"
BK_SIZE=$(wc -c < "$PRIV/coordinator_backup-$TS.json" | tr -d ' ')
[ "$BK_SIZE" -gt 1000 ] || die "coordinator backup too small ($BK_SIZE bytes)"
MID="wq422-$(echo "$TS" | tr 'A-Z' 'a-z')"
kubectl -n $NS patch replicationsource $DEPLOY --type merge -p "{\"spec\":{\"trigger\":{\"manual\":\"$MID\"}}}" >/dev/null
for _ in $(seq 1 60); do
  [ "$(kubectl -n $NS get replicationsource $DEPLOY -o jsonpath='{.status.lastManualSync}')" = "$MID" ] && break; sleep 10
done
VS=$(kubectl -n $NS get replicationsource $DEPLOY -o jsonpath='{.status.lastManualSync} {.status.latestMoverStatus.result}')
kubectl -n $NS patch replicationsource $DEPLOY --type merge -p '{"spec":{"trigger":{"manual":null}}}' >/dev/null
[ "$VS" = "$MID Successful" ] || die "VolSync manual sync not successful ($VS)"
log "backups: coordinator_backup $BK_SIZE bytes (private dir), VolSync $MID Successful"
ops executed "{\"step\":\"backup\",\"coordinator_backup_bytes\":$BK_SIZE,\"volsync\":\"$MID Successful\"}"

# ---------------------------------------------------------------- 2. watchdog report-only during the window
OLD_WD=$(kubectl -n observability get cm aiops-mode -o jsonpath='{.data.runbook\.z2m_watchdog}')
OLD_WD=${OLD_WD:-aan}
kubectl -n observability patch cm aiops-mode --type merge -p '{"data":{"runbook.z2m_watchdog":"alleen-melden"}}' >/dev/null \
  || die "could not set watchdog to alleen-melden"
WD_SET=1
[ "$(kubectl -n observability get cm aiops-mode -o jsonpath='{.data.runbook\.z2m_watchdog}')" = alleen-melden ] || die "watchdog readback"
ops executed "{\"step\":\"watchdog\",\"runbook.z2m_watchdog\":\"alleen-melden\",\"restore_to\":\"$OLD_WD\"}"

# ---------------------------------------------------------------- helpers for flash + canary
flash() {  # flash <url> <expected-version>
  log "OTA -> $2"
  curl -s -m20 -G "$SLZB/api2" --data-urlencode "action=8" --data-urlencode "fwUrl=$1" >/dev/null
  sleep 60
  for _ in $(seq 1 54); do                      # up to ~10 min
    [ "$(slzb_param espRev)" = "$2" ] && return 0; sleep 10
  done
  return 1
}
z2m_restart() {
  kubectl -n $NS rollout restart deploy/$DEPLOY >/dev/null && kubectl -n $NS rollout status deploy/$DEPLOY --timeout=300s >/dev/null
}
canary() {  # GREEN if, over the CANARY_MIN min after the Z2M restart: lines >= 80% of the baseline rate,
            # reporting devices >= baseline - 1, no INVALID_PARAM, radio fw unchanged (Atlas 2026-12-15)
  sleep $((CANARY_MIN * 60))
  C_LINES=$(dev_lines $CANARY_MIN); C_DEV=$(dev_count $CANARY_MIN); C_INV=$(invalid $CANARY_MIN)
  C_ZB=$(slzb_param zbRev)
  log "canary: lines=$C_LINES (base $B_LINES) devices=$C_DEV (base $B_DEV) invalid=$C_INV radio=$C_ZB"
  [ "${C_LINES%.*}" -ge $(( ${B_LINES%.*} * 8 / 10 )) ] && [ "${C_DEV%.*}" -ge $(( ${B_DEV%.*} - 1 )) ] \
    && [ "${C_INV%.*}" = 0 ] && [ "$C_ZB" = "$ZB_FW" ]
}
rollback() {
  log "== rollback to $OS_OLD"
  if flash "$URL_OLD" "$OS_OLD"; then RB="os $OS_OLD"; else RB="downgrade FAILED, SLZB not back on $OS_OLD"; fi
  z2m_restart && RB="$RB, z2m restarted" || RB="$RB, z2m restart FAILED"
  ops rolled_back "{\"why\":\"$1\",\"rollback\":\"$RB\"}"
  die "$1 -> $RB (morning: check by hand; the watchdog mode is restored by the trap)"
}

# ---------------------------------------------------------------- 3. update + 4. Z2M restart + 5. canary
ops executed "{\"step\":\"ota\",\"from\":\"$OS_OLD\",\"to\":\"$OS_NEW\",\"url\":\"$URL_NEW\"}"
flash "$URL_NEW" "$OS_NEW" || rollback "SLZB not back on $OS_NEW within 10 min"
[ "$(slzb_param zbRev)" = "$ZB_FW" ] || rollback "radio firmware changed during the OS update"
z2m_restart || rollback "Z2M rollout after update failed"
ops executed "{\"step\":\"z2m_restart\",\"os\":\"$OS_NEW\"}"
canary || rollback "canary RED (lines $C_LINES/$B_LINES, devices $C_DEV/$B_DEV, invalid $C_INV)"
ops validated "{\"status\":\"pass\",\"os\":\"$OS_NEW\",\"radio\":\"$ZB_FW\",\"canary\":{\"lines_30m\":$C_LINES,\"baseline_lines_30m\":$B_LINES,\"devices\":$C_DEV,\"baseline_devices\":$B_DEV,\"invalid_param\":0}}"
log "RESULT GREEN: SLZB-OS $OS_NEW, Z2M healthy; watchdog mode restored by the trap"
