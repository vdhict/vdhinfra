#!/usr/bin/env bash
# wq-422: SLZB-OS v3.2.8 -> v3.4.7 on the Zigbee coordinator (SLZB-06P10), by day with the owner at home.
# Usage:  hack/ops/wq-422-slzb-os-update.sh --dry-run [--window day|night] [--confirm-owner-home]
#                                                 preflight + baseline only, no writes (no chg id)
#         hack/ops/wq-422-slzb-os-update.sh --go <chg-id> [--window day|night] [--confirm-owner-home]
#         Options may come in any order; only --go takes a value (the chg id).
#           --window day   (default) start 09:00-16:00 local; REQUIRES --confirm-owner-home AND the owner's
#                          HA person entity = home (entity id from a private local file, never in
#                          this repo), because a rollback without hands on the SLZB is not certain
#           --window night start 01:00-05:00 local (only once a hands-free rollback is proven)
# Flow (--go): window + owner check -> preflight (versions, radio auto-update off, firmware files pinned by
#   SHA-256 + size, probe) -> baseline (device lines + reporting devices, 30 min)
#   -> copy Z2M coordinator backup to the private backup dir -> VolSync zigbee2mqtt manual sync
#   -> watchdog runbook.z2m_watchdog = alleen-melden (old value restored by the EXIT trap)
#   -> SLZB-OS OTA: POST /api2, form body action=8&fwUrl=... (as pysmlight web.py fw_update, ESP mode;
#      checked at pysmlight f90e495006). HTTP code + first 200 chars of the reply go to the run log.
#      Reply 4xx/5xx -> stop, exit 3: no wait, no reflash, Z2M untouched, watchdog restored by the trap.
#      No reply (HTTP 000, Argus C6) -> poll espRev read-only for the same 10 min: v3.4.7 = continue the
#      normal path; still v3.2.8 = stop exit 3; unreadable/other = stop (exit 1) for a hands-on check.
#   -> wait espRev == v3.4.7 -> check radio fw unchanged
#   -> Z2M rollout restart -> 30 min canary
#   -> GREEN: validated | measured RED: rollback (only if the device really runs v3.4.7) + Z2M restart
#   -> canary UNREADABLE (Loki/SLZB unreachable): stop, state unknown, NO downgrade (hands-on with the owner).
# Logging: one opslog line per step (actor ha-engineer). No ntfy, no HA notification: no sound.
# The ONLY device writes are the OTA POSTs (update, and on a measured RED the downgrade). Never the "Zigbee
# restart" button (CMD_ZB_RST): it reproduces the silent-radio fault (wq-420 research).
# The rollback (downgrade to the unlisted v3.2.8 by URL) is NOT confirmed by SMLIGHT: see the chg record.
# Argus review chg-2026-12-15-010: C1 pinned firmware, C2 baseline fail-closed, C3 unreadable != RED,
# C4 rollback reads the version first, C5 header + aiops-mode read. Tests: hack/ops/wq-422-slzb-os-update.test.sh
set -uo pipefail

SLZB="http://slzb.vdh.lan"
OS_NEW="v3.4.7";  URL_NEW="https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.4.7-ota.bin"
OS_OLD="v3.2.8";  URL_OLD="https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.2.8-ota.bin"
# Pinned 2026-12-15 from two separate downloads each (identical); SMLIGHT publishes no hash manifest.
SHA_NEW="7c36239a2ee86cd4855262eebbefef1efa4f1fbfd47ce7cd30dea54da96b55e6"; SIZE_NEW=2860752
SHA_OLD="2d884f900650e681cab8b3a6fb898496741fd5a78d24fc9a1f65db1fce41a214"; SIZE_OLD=2654592
ZB_FW="20260311"                                  # radio firmware must NOT change in this change
NS=home-automation; DEPLOY=zigbee2mqtt
PRIV="${HOME}/backups/vdhinfra-private-20261206/ops/evidence/wq-422"
OPSLOG="${HOME}/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh"
LOKI_PORT=13122
CANARY_MIN=30                                     # canary and baseline window (Atlas 2026-12-15)
MIN_BASE_LINES=200                                # 30 min norm is ~550; below = radio already silent
MIN_BASE_DEV=5                                    # 30 min norm is ~11 reporting devices
DEV_FILTER="|~ \`topic .zigbee2mqtt/0x[0-9a-f]+', payload\`"
STREAM='{namespace="home-automation", app="zigbee2mqtt"}'
PF=""; OLD_WD=""; WD_SET=0; MODE=""; CHG=""

# ================================================================ functions
log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
die() { log "RED: $*"; exit 1; }
stop() { local rc="$1"; shift; log "RED: $*"; exit "$rc"; }   # stop <exit code> <message>
EXIT_OTA_REFUSED=3                                # SLZB did not accept the OTA command: nothing changed
USAGE="usage: $0 --dry-run [--window day|night] [--confirm-owner-home] | --go <chg-id> [--window day|night] [--confirm-owner-home]"
isnum() { [[ "${1:-}" =~ ^[0-9]+(\.[0-9]+)?$ ]]; }
int() { printf '%s' "${1%%.*}"; }
ops() {  # ops <event> <json>
  [ "$MODE" = "--go" ] || return 0
  "$OPSLOG" change event "$CHG" "$1" --actor ha-engineer --payload-json "$2" >/dev/null 2>&1 || log "warn: opslog $1 not written"
}
slzb_param() { curl -s -m8 "$SLZB/api2?action=1&param=$1"; }

loki_up() {   # (re)start the Loki port-forward until /ready answers; return 1 if it never does
  curl -s -m3 "localhost:${LOKI_PORT}/ready" 2>/dev/null | grep -q ready && return 0
  [ -n "$PF" ] && kill "$PF" 2>/dev/null
  kubectl -n observability port-forward svc/loki ${LOKI_PORT}:3100 >/dev/null 2>&1 & PF=$!
  for _ in $(seq 1 20); do curl -s -m2 "localhost:${LOKI_PORT}/ready" 2>/dev/null | grep -q ready && return 0; sleep 1; done
  return 1
}
# Loki instant query. Prints the value, "0" for a successful EMPTY result (no matching lines), and NOTHING
# when Loki is unreachable or answers an error: callers treat non-numeric as "unreadable", never as 0.
lq() { curl -s -m30 -G "localhost:${LOKI_PORT}/loki/api/v1/query" --data-urlencode "query=$1" 2>/dev/null \
         | jq -r 'if .status == "success" then (.data.result[0].value[1] // "0") else empty end' 2>/dev/null; }
dev_lines() { lq "sum(count_over_time(${STREAM} ${DEV_FILTER} [${1}m]))"; }
dev_count() { lq "count(sum by (t) (count_over_time(${STREAM} ${DEV_FILTER} | regexp \`topic .zigbee2mqtt/(?P<t>0x[0-9a-f]+)\` [${1}m])))"; }
invalid()   { lq "sum(count_over_time(${STREAM} |= \`INVALID_PARAM\` [${1}m]))"; }

fw_check() {  # fw_check <url> <sha256> <size> <dir>: download, compare size + SHA-256
  local f="$4/$(basename "$1")" sz sh
  curl -sf -m180 -o "$f" "$1" || { log "download failed: $1"; return 1; }
  sz=$(wc -c < "$f" | tr -d ' '); sh=$(shasum -a 256 "$f" | cut -d' ' -f1)
  [ "$sz" = "$3" ] && [ "$sh" = "$2" ] && return 0
  log "firmware mismatch $(basename "$1"): size $sz (want $3) sha256 $sh (want $2)"; return 1
}

baseline_ok() {   # C2: both values readable, numeric and above the floor
  isnum "$B_LINES" && isnum "$B_DEV" || { log "baseline unreadable (lines '$B_LINES', devices '$B_DEV')"; return 1; }
  [ "$(int "$B_LINES")" -ge $MIN_BASE_LINES ] || { log "baseline lines $B_LINES < $MIN_BASE_LINES"; return 1; }
  [ "$(int "$B_DEV")" -ge $MIN_BASE_DEV ] || { log "baseline devices $B_DEV < $MIN_BASE_DEV"; return 1; }
}

# canary_verdict: GREEN | RED | UNREADABLE from C_LINES C_DEV C_INV C_ZB vs B_LINES B_DEV (C3)
canary_verdict() {
  if ! isnum "$C_LINES" || ! isnum "$C_DEV" || ! isnum "$C_INV" || [ -z "${C_ZB:-}" ]; then echo UNREADABLE; return; fi
  if [ "$(int "$C_LINES")" -ge $(( $(int "$B_LINES") * 8 / 10 )) ] && [ "$(int "$C_DEV")" -ge $(( $(int "$B_DEV") - 1 )) ] \
     && [ "$(int "$C_INV")" = 0 ] && [ "$C_ZB" = "$ZB_FW" ]; then echo GREEN; else echo RED; fi
}
canary() {  # lines >= 80% of baseline, devices >= baseline - 1, no INVALID_PARAM, radio fw unchanged
  sleep $((CANARY_MIN * 60))
  loki_up || log "Loki port-forward not ready before the canary queries"
  C_LINES=$(dev_lines $CANARY_MIN); C_DEV=$(dev_count $CANARY_MIN); C_INV=$(invalid $CANARY_MIN)
  C_ZB=$(slzb_param zbRev)
  log "canary: lines=${C_LINES:-?} (base $B_LINES) devices=${C_DEV:-?} (base $B_DEV) invalid=${C_INV:-?} radio=${C_ZB:-?}"
  VERDICT=$(canary_verdict)
}

# ota_post <url>: the OTA command exactly as pysmlight fw_update (ESP): POST /api2, form-encoded body
# action=8&fwUrl=<url>, no other fields. Logs HTTP code + first 200 chars of the reply (printable only).
# Sets OTA_CODE. Returns 0 only on HTTP 200.
ota_post() {
  local out body
  out=$(curl -s -m20 -X POST -H "Content-Type: application/x-www-form-urlencoded" \
          --data-urlencode "action=8" --data-urlencode "fwUrl=$1" -w '\n%{http_code}' "$SLZB/api2" 2>/dev/null)
  OTA_CODE="${out##*$'\n'}"; body="${out%$'\n'*}"; [ "$body" = "$out" ] && body=""
  body=$(printf '%s' "$body" | tr '\r\n\t' '   ' | LC_ALL=C tr -cd '[:print:]' | cut -c1-200)
  log "OTA reply: HTTP ${OTA_CODE:-none} body: '${body}'"
  [ "$OTA_CODE" = 200 ]
}
flash() {  # flash <url> <expected-version>: 0 on version, 1 not on version within ~10 min, 3 OTA refused
  log "OTA -> $2"
  ota_post "$1" || return $EXIT_OTA_REFUSED
  wait_version "$2"
}
wait_version() {  # wait_version <version>: read-only espRev poll, up to ~10 min; sets LAST_ESP (last read)
  sleep 60
  for _ in $(seq 1 54); do
    LAST_ESP=$(slzb_param espRev)
    [ "$LAST_ESP" = "$1" ] && return 0; sleep 10
  done
  return 1
}
radio_after_flash() {  # SAME | CHANGED | UNREADABLE; up to 3 reads, RETRY_WAIT s apart (Argus 43530bfb)
  local zb
  for i in 1 2 3; do
    zb=$(slzb_param zbRev)
    if [ -n "$zb" ]; then [ "$zb" = "$ZB_FW" ] && echo SAME || echo CHANGED; return; fi
    [ "$i" -lt 3 ] && sleep "${RETRY_WAIT:-10}"
  done
  echo UNREADABLE
}
z2m_restart() {
  kubectl -n $NS rollout restart deploy/$DEPLOY >/dev/null && kubectl -n $NS rollout status deploy/$DEPLOY --timeout=300s >/dev/null
}
rollback() {  # C4: read the running version first; only a device that really runs v3.4.7 is downgraded
  local cur; cur=$(slzb_param espRev)
  log "== rollback ($1); SLZB-OS now '${cur:-unreachable}'"
  case "$cur" in
    "$OS_NEW") flash "$URL_OLD" "$OS_OLD"; case $? in
                 0) RB="os $OS_OLD" ;;
                 "$EXIT_OTA_REFUSED") RB="downgrade OTA refused (HTTP ${OTA_CODE:-none}), SLZB still on $OS_NEW" ;;
                 *) RB="downgrade FAILED, SLZB not back on $OS_OLD" ;;
               esac ;;
    "$OS_OLD") RB="update did not take, still $OS_OLD: no reflash" ;;
    *)         RB="SLZB-OS unreadable ('${cur}'): NO blind OTA, hands-on check with the owner"
               ops rolled_back "{\"why\":\"$1\",\"rollback\":\"$RB\"}"
               die "$1 -> $RB" ;;
  esac
  z2m_restart && RB="$RB, z2m restarted" || RB="$RB, z2m restart FAILED"
  ops rolled_back "{\"why\":\"$1\",\"rollback\":\"$RB\"}"
  die "$1 -> $RB (check by hand with the owner; the watchdog mode is restored by the trap)"
}
# update_step: the OS update. A refused OTA (HTTP 4xx/5xx) stops with EXIT_OTA_REFUSED: no wait, no
# reflash, no Z2M restart; the EXIT trap restores the watchdog. HTTP 000 = no reply (Argus C6/C7): the
# device MAY have started, so poll espRev read-only for the same 10 min and decide on what it runs.
update_step() {
  flash "$URL_NEW" "$OS_NEW"; local rc=$?
  case "$rc" in
    0) return 0 ;;
    "$EXIT_OTA_REFUSED")
       if [ "${OTA_CODE:-000}" = 000 ]; then
         ops executed "{\"step\":\"ota_reply\",\"status\":\"unknown\",\"http\":\"000\",\"why\":\"no HTTP reply; the device may have started\",\"next\":\"poll espRev 10 min\"}"
         LAST_ESP=""
         if wait_version "$OS_NEW"; then
           log "no HTTP reply, but SLZB-OS is now $OS_NEW: continuing the normal path"
           return 0
         fi
         case "$LAST_ESP" in
           "$OS_OLD") ops executed "{\"step\":\"ota_reply\",\"status\":\"not_started\",\"http\":\"000\",\"os\":\"$OS_OLD\",\"rollback\":\"none needed, still $OS_OLD\"}"
                      stop $EXIT_OTA_REFUSED "OTA got no HTTP reply and SLZB-OS is still $OS_OLD after 10 min: no reflash, Z2M untouched" ;;
           *)         ops executed "{\"step\":\"ota_reply\",\"status\":\"unknown\",\"http\":\"000\",\"rollback\":\"none, hands-on check\"}"
                      die "OTA got no HTTP reply and SLZB-OS is '${LAST_ESP:-unreadable}' after 10 min: state unknown, NO reflash; check by hand with the owner" ;;
         esac
       fi
       ops executed "{\"step\":\"ota_reply\",\"status\":\"refused\",\"http\":\"${OTA_CODE}\",\"rollback\":\"none needed, nothing flashed\"}"
       stop $EXIT_OTA_REFUSED "SLZB refused the OTA command (HTTP $OTA_CODE): no wait, no reflash, Z2M untouched" ;;
    *) rollback "SLZB not back on $OS_NEW within 10 min" ;;
  esac
}
# parse_args "$@": sets MODE CHG WINDOW OWNER_HOME; prints usage and returns 2 on any error.
parse_args() {
  MODE=""; CHG=""; WINDOW=day; OWNER_HOME=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) [ -z "$MODE" ] || { echo "$USAGE"; return 2; }; MODE=--dry-run; shift ;;
      --go)      [ -z "$MODE" ] && [ $# -ge 2 ] || { echo "$USAGE"; return 2; }; MODE=--go; CHG="$2"; shift 2 ;;
      --window)  [ $# -ge 2 ] || { echo "$USAGE"; return 2; }
                 case "$2" in day|night) WINDOW="$2" ;; *) echo "--window must be day or night"; echo "$USAGE"; return 2 ;; esac
                 shift 2 ;;
      --confirm-owner-home) OWNER_HOME=1; shift ;;
      *) echo "unknown option $1"; echo "$USAGE"; return 2 ;;
    esac
  done
  [ -n "$MODE" ] || { echo "$USAGE"; return 2; }
  if [ "$MODE" = --go ] && ! [[ "$CHG" =~ ^chg-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{3}$ ]]; then
    echo "--go needs a chg id (chg-YYYY-MM-DD-NNN)"; echo "$USAGE"; return 2
  fi
  return 0
}
cleanup() {
  if [ "$WD_SET" = 1 ]; then
    kubectl -n observability patch cm aiops-mode --type merge \
      -p "{\"data\":{\"runbook.z2m_watchdog\":\"${OLD_WD}\"}}" >/dev/null 2>&1 \
      && log "watchdog runbook.z2m_watchdog restored to ${OLD_WD}" \
      || log "RED: could not restore runbook.z2m_watchdog to ${OLD_WD}: do it by hand"
  fi
  [ -n "$PF" ] && kill "$PF" 2>/dev/null
  return 0
}

# Tests source this file with WQ422_LIB=1 to get the functions only.
[ "${WQ422_LIB:-0}" = 1 ] && return 0

# ================================================================ main
parse_args "$@" || exit 2
eval "$(mise env -s bash 2>/dev/null)" 2>/dev/null || true
TS=$(date -u +%Y%m%dT%H%M%SZ)
trap cleanup EXIT
loki_up || die "Loki port-forward not ready"

# ---------------------------------------------------------------- 0. window + owner + preflight
H=$(TZ=Europe/Amsterdam date +%H); H=${H#0}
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
# new OS may flash new radio firmware on its own. Read-only: the OTA settings page carries the value in its
# respValuesArr response HEADER (JSON); only the "enabled" key is extracted, nothing else is printed or stored.
ZB_AUTO=$(curl -s -m10 -o /dev/null -D - "$SLZB/api2?action=0&page=7" | tr -d '\r' \
  | sed -n 's/^[Rr]esp[Vv]alues[Aa]rr: //p' | head -1 | jq -r 'if has("enabled") then (.enabled|tostring) else "missing" end' 2>/dev/null)
log "radio auto-update enabled: ${ZB_AUTO:-unreadable}"
[ "$ZB_AUTO" = "false" ] || die "SLZB 'Zigbee automatic update' is '${ZB_AUTO:-unreadable}', must be false (switch it off in the UI first)"
# C1: both firmware files downloaded and compared against the pinned size + SHA-256, BEFORE any backup or write.
FWDIR=$(mktemp -d "${TMPDIR:-/tmp}/wq422-fw.XXXXXX")
fw_check "$URL_NEW" "$SHA_NEW" "$SIZE_NEW" "$FWDIR" || die "firmware $OS_NEW does not match the pinned hash/size"
fw_check "$URL_OLD" "$SHA_OLD" "$SIZE_OLD" "$FWDIR" || die "firmware $OS_OLD does not match the pinned hash/size"
log "firmware pinned: $OS_NEW + $OS_OLD size and SHA-256 match ($FWDIR)"
PROBE=$(kubectl get --raw "/api/v1/namespaces/observability/services/prometheus-operated:9090/proxy/api/v1/query?query=min_over_time(probe_success%7Btarget_friendly%3D%22slzb-06%22%7D%5B15m%5D)" 2>/dev/null \
        | jq -r '.data.result[0].value[1] // "?"')
[ "$PROBE" = "1" ] || die "blackbox probe slzb-06 not green for 15 min ($PROBE)"
B_LINES=$(dev_lines $CANARY_MIN); B_DEV=$(dev_count $CANARY_MIN)
log "baseline: device lines ${CANARY_MIN}m=${B_LINES:-unreadable}, reporting devices ${CANARY_MIN}m=${B_DEV:-unreadable}"
baseline_ok || die "baseline not usable: radio silent or Loki unreadable; fix first, do not update"
if [ "$MODE" = "--dry-run" ]; then log "RESULT dry-run GREEN (no writes)"; exit 0; fi
ops executed "{\"step\":\"preflight\",\"os\":\"$ESP\",\"radio\":\"$ZB\",\"probe\":1,\"firmware_pinned\":true,\"window\":\"$WINDOW\",\"owner_home_confirmed\":$OWNER_HOME,\"baseline_lines_30m\":$B_LINES,\"baseline_devices_30m\":$B_DEV}"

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
# C5: a failed read stops here (nothing changed yet); an absent key means "aan" (z2m_watchdog.py default).
OLD_WD=$(kubectl -n observability get cm aiops-mode -o jsonpath='{.data.runbook\.z2m_watchdog}') \
  || die "could not read ConfigMap aiops-mode"
OLD_WD=${OLD_WD:-aan}
kubectl -n observability patch cm aiops-mode --type merge -p '{"data":{"runbook.z2m_watchdog":"alleen-melden"}}' >/dev/null \
  || die "could not set watchdog to alleen-melden"
WD_SET=1
[ "$(kubectl -n observability get cm aiops-mode -o jsonpath='{.data.runbook\.z2m_watchdog}')" = alleen-melden ] || die "watchdog readback"
ops executed "{\"step\":\"watchdog\",\"runbook.z2m_watchdog\":\"alleen-melden\",\"restore_to\":\"$OLD_WD\"}"

# ---------------------------------------------------------------- 3. update + 4. Z2M restart + 5. canary
ops executed "{\"step\":\"ota\",\"from\":\"$OS_OLD\",\"to\":\"$OS_NEW\",\"url\":\"$URL_NEW\",\"sha256\":\"$SHA_NEW\"}"
update_step
case "$(radio_after_flash)" in
  SAME)    ;;
  CHANGED) rollback "radio firmware changed during the OS update" ;;
  *)       ops executed "{\"step\":\"radio_check\",\"status\":\"unknown\",\"why\":\"radio firmware unreadable 3x after the OS update\",\"rollback\":\"none\"}"
           die "radio firmware unreadable 3x after the OS update: state unknown, NO downgrade; check by hand with the owner" ;;
esac
z2m_restart || rollback "Z2M rollout after update failed"
ops executed "{\"step\":\"z2m_restart\",\"os\":\"$OS_NEW\"}"
canary
case "$VERDICT" in
  GREEN) ops validated "{\"status\":\"pass\",\"os\":\"$OS_NEW\",\"radio\":\"$ZB_FW\",\"canary\":{\"lines_30m\":$C_LINES,\"baseline_lines_30m\":$B_LINES,\"devices\":$C_DEV,\"baseline_devices\":$B_DEV,\"invalid_param\":0}}"
         log "RESULT GREEN: SLZB-OS $OS_NEW, Z2M healthy; watchdog mode restored by the trap" ;;
  RED)   rollback "canary RED (lines $C_LINES/$B_LINES, devices $C_DEV/$B_DEV, invalid $C_INV, radio $C_ZB)" ;;
  *)     ops executed "{\"step\":\"canary\",\"status\":\"unknown\",\"why\":\"canary unreadable (Loki or SLZB not reachable)\",\"rollback\":\"none\"}"
         die "canary UNREADABLE: state unknown, NO downgrade; check by hand with the owner" ;;
esac
