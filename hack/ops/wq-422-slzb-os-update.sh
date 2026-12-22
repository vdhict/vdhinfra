#!/usr/bin/env bash
# wq-422: SLZB-OS v3.2.8 -> v3.4.7 on the Zigbee coordinator (SLZB-06P10), by day with the owner at home.
# Usage:  hack/ops/wq-422-slzb-os-update.sh --dry-run [--phase update|restart] [--window day|night] [--confirm-owner-home] [--ota-mode url|upload]
#                                                 preflight + baseline only, no writes (no chg id)
#         hack/ops/wq-422-slzb-os-update.sh --go <chg-id> [--phase update|restart] [--window day|night] [--confirm-owner-home] [--ota-mode url|upload]
#         Options may come in any order; only --go takes a value (the chg id).
#           --ota-mode url     (default) the device fetches the pinned file itself: POST /api2 action=8&fwUrl=...
#           --ota-mode upload  (2026-12-22) this script uploads the pinned file it already downloaded and
#                              hash-checked: multipart POST /esp32update, one file field "update", exactly as the
#                              SLZB-OS v3.2.8 web UI form Settings > OTA > Core OTA Update (#esp32otaForm in the
#                              device's own /js/functions.js). The SHA-256 and size are checked once more right
#                              before the upload; a dry run never uploads. Same baseline, canary, no-progress stop
#                              and rollback (the rollback uploads the pinned v3.2.8 file). Why: two URL OTAs
#                              (chg-2026-12-18, chg-2026-12-22-017) never started a download on v3.2.8.
#           --phase update   (default) the OS update, flow below
#           --phase restart  a separate first phase (chg-2026-12-21-920 follow-up): restart the SLZB itself
#                            (ESP reboot, GET /api2?action=4&cmd=3 as pysmlight reboot(); NOT the Zigbee restart
#                            button), confirm it really rebooted (uptime reset), Z2M rollout restart, 30 min
#                            canary (45 min). No OTA. Run it as its own change, then the update phase as another.
#           --window day   (default) start 09:00-16:00 local; REQUIRES --confirm-owner-home AND the owner's
#                          HA person entity = home (entity id from a private local file, never in
#                          this repo), because a rollback without hands on the SLZB is not certain
#           --window night start 01:00-05:00 local (only once a hands-free rollback is proven)
# Flow (--go): window + owner check -> preflight (versions, radio auto-update off, firmware files pinned by
#   SHA-256 + size, probe) -> baseline (device lines + reporting devices, 45 min; devices HA already shows unavailable are left out and logged)
#   -> copy Z2M coordinator backup to the private backup dir -> VolSync zigbee2mqtt manual sync
#   -> watchdog runbook.z2m_watchdog = alleen-melden (old value restored by the EXIT trap)
#   -> SLZB-OS OTA: POST /api2, form body action=8&fwUrl=... (as pysmlight web.py fw_update, ESP mode;
#      checked at pysmlight f90e495006). HTTP code + first 200 chars of the reply go to the run log.
#      Reply 4xx/5xx -> stop, exit 3: no wait, no reflash, Z2M untouched, watchdog restored by the trap.
#      No reply (HTTP 000, Argus C6) -> poll espRev read-only for the same 10 min: v3.4.7 = continue the
#      normal path; still v3.2.8 = stop exit 3; unreadable/other = stop (exit 1) for a hands-on check.
#      Since 2026-12-21: the SLZB log (GET /api2?action=5) is copied to a private file every LOG_POLL_S s
#      from just before the POST until the end; within DL_START_S (120 s) after the POST a sign that the device
#      really started (reboot seen by uptime, version already new, 2 unreachable reads, or an OTA/download line
#      in the new device log) must show up, else stop exit 4: Z2M NOT restarted, no reflash, no rollback.
#   -> wait espRev == v3.4.7 -> check radio fw unchanged
#   -> Z2M rollout restart -> 45 min canary, per device: names of silent base devices in the log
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
# SMLIGHT publishes no hash manifest. v3.2.8 pinned 2026-12-15, v3.4.7 pinned 2026-12-15 and re-checked 2026-12-21: each computed by
# this team with shasum -a 256 over two separate downloads of the vendor URL (identical; size = wc -c, equal
# to the server Content-Length; Last-Modified of v3.4.7 on the server: 2026-12-01 17:30:12 GMT).
SHA_NEW="7c36239a2ee86cd4855262eebbefef1efa4f1fbfd47ce7cd30dea54da96b55e6"; SIZE_NEW=2860752
SHA_OLD="2d884f900650e681cab8b3a6fb898496741fd5a78d24fc9a1f65db1fce41a214"; SIZE_OLD=2654592
ZB_FW="20260311"                                  # radio firmware must NOT change in this change
export LC_ALL=C                                   # comm and sort need one collation; without a UTF-8 locale the base was unreadable (2026-12-22)
NS=home-automation; DEPLOY=zigbee2mqtt
PRIV="${HOME}/backups/vdhinfra-private-20261206/ops/evidence/wq-422"
OPSLOG="${HOME}/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh"
LOKI_PORT=13122
CANARY_MIN=${CANARY_MIN:-45}                      # canary and baseline window: 45 min since 2026-12-22, battery devices report sparsely (Argus, chg-2026-12-22-015 RED was a 30 min artefact)
HA_CLI=${HA_CLI:-${HOME}/Code/homelab-migration/ha-cli.sh}
PROBE_WAIT_S=${PROBE_WAIT_S:-60}                  # canary: wait after the get requests for the answers
LOCK_FILE=${LOCK_FILE:-$(cd "$(dirname "${OPSLOG}")/../.." 2>/dev/null && pwd)/ops/locks/ha.integ.zigbee2mqtt}   # slot, same repo as the ops log
MIN_BASE_LINES=200                                # 30 min norm is ~550; below = radio already silent
MIN_BASE_DEV=5                                    # norm is ~12 reporting devices (of 25, 3 offline) per 30 to 45 min
DEV_FILTER="|~ \`topic .zigbee2mqtt/0x[0-9a-f]+', payload\`"
STREAM='{namespace="home-automation", app="zigbee2mqtt"}'
PF=""; OLD_WD=""; WD_SET=0; MODE=""; CHG=""; PHASE=update; OTA_MODE=url; FWDIR=""
UPLOAD_TIMEOUT_S=${UPLOAD_TIMEOUT_S:-300}         # upload route: the whole multipart POST
LOGPID=""
# Timing knobs (seconds / counts): tests shrink them, a real run keeps the defaults.
LOG_POLL_S=${LOG_POLL_S:-5}                       # SLZB log copy interval during the OTA
DL_START_S=${DL_START_S:-120}                     # download must show a sign within this time after the POST
DL_POLL_S=${DL_POLL_S:-5}
WAIT_FIRST_S=${WAIT_FIRST_S:-60}; WAIT_TRIES=${WAIT_TRIES:-54}; WAIT_STEP_S=${WAIT_STEP_S:-10}   # version wait ~10 min
REBOOT_TRIES=${REBOOT_TRIES:-60}; REBOOT_STEP_S=${REBOOT_STEP_S:-10}   # restart phase: back within ~10 min
REBOOT_MAX_UPTIME_MIN=${REBOOT_MAX_UPTIME_MIN:-15}   # "really rebooted" = uptime below this afterwards
# Log pattern: a guess (no successful OTA log seen yet); anchored on whole words, never on a bare "update".
OTA_LOG_RE=${OTA_LOG_RE:-'(^|[^a-z])(ota|fota|downloading|firmware (update|download))([^a-z]|$)'}
NO_DL_WATCH_TRIES=${NO_DL_WATCH_TRIES:-60}; NO_DL_WATCH_STEP_S=${NO_DL_WATCH_STEP_S:-10}   # exit-4 read-only watch ~10 min
SLZB_LOG_DIR=${SLZB_LOG_DIR:-${HOME}/.local/state/slzb}

# ================================================================ functions
log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
die() { log "RED: $*"; exit 1; }
stop() { local rc="$1"; shift; log "RED: $*"; exit "$rc"; }   # stop <exit code> <message>
EXIT_OTA_REFUSED=3                                # SLZB did not accept the OTA command: nothing changed
EXIT_NO_DOWNLOAD=4                                # SLZB said ok but showed no sign of a download: Z2M untouched
EXIT_RESTART_FAILED=5                             # restart phase: SLZB did not (visibly) reboot
USAGE="usage: $0 --dry-run [--phase update|restart] [--window day|night] [--confirm-owner-home] [--ota-mode url|upload] | --go <chg-id> [--phase update|restart] [--window day|night] [--confirm-owner-home] [--ota-mode url|upload]"
isnum() { [[ "${1:-}" =~ ^[0-9]+(\.[0-9]+)?$ ]]; }
int() { printf '%s' "${1%%.*}"; }
ops() {  # ops <event> <json>
  [ "$MODE" = "--go" ] || return 0
  "$OPSLOG" change event "$CHG" "$1" --actor ha-engineer --payload-json "$2" >/dev/null 2>&1 || log "warn: opslog $1 not written"
}
slzb_param() { curl -s -m8 "$SLZB/api2?action=1&param=$1"; }
slzb_log_fetch() { curl -s -m8 "$SLZB/api2?action=5"; }   # the device's own log buffer (a few minutes, probe-noise heavy)
# slzb_uptime_min: SLZB uptime in minutes from the dashboard page header ("[U_time]^ 37^17^45" = days^hours^min);
# prints nothing when unreadable. Read-only.
slzb_uptime_min() {
  local u re='\^[[:space:]]*([0-9]+)\^([0-9]+)\^([0-9]+)'
  u=$(curl -s -m8 -o /dev/null -D - "$SLZB/api2?action=0&page=0" | tr -d '\r' \
        | sed -n 's/^[Rr]esp[Vv]alues[Aa]rr: //p' | head -1 | jq -r '.uptime // empty' 2>/dev/null)
  [[ "$u" =~ $re ]] || return 0
  echo $(( 10#${BASH_REMATCH[1]} * 1440 + 10#${BASH_REMATCH[2]} * 60 + 10#${BASH_REMATCH[3]} ))
}
# Device log capture (2026-12-21: the run of chg-2026-12-21-920 lost the log, the buffer keeps minutes and the
# 6638 probe fills it). SLZB_LOG_FILE (mode 600) gets every line once; SEEN is the set already copied.
slzb_log_init() {
  install -d -m 700 "$SLZB_LOG_DIR"; chmod 700 "$SLZB_LOG_DIR"
  SLZB_LOG_FILE="${SLZB_LOG_FILE:-$SLZB_LOG_DIR/${CHG:-dry-run}-$(date -u +%Y%m%dT%H%M%SZ)-slzb-device.log}"
  : > "$SLZB_LOG_FILE"; chmod 600 "$SLZB_LOG_FILE"
  SLZB_LOG_SEEN="$SLZB_LOG_FILE.seen"; : > "$SLZB_LOG_SEEN"; chmod 600 "$SLZB_LOG_SEEN"
  LOG_EMPTY_READS=0
}
slzb_log_snap() {   # one copy: append the lines not seen before; prints how many were new
  local snap new
  snap=$(slzb_log_fetch 2>/dev/null)
  if [ -z "$snap" ]; then LOG_EMPTY_READS=$((LOG_EMPTY_READS + 1)); echo 0; return 0; fi
  new=$(printf '%s\n' "$snap" | grep -vxFf "$SLZB_LOG_SEEN")
  [ -n "$new" ] || { echo 0; return 0; }
  printf '%s\n' "$new" >> "$SLZB_LOG_FILE"; printf '%s\n' "$new" >> "$SLZB_LOG_SEEN"
  printf '%s\n' "$new" | wc -l | tr -d ' '
}
slzb_log_start() {  # background copier every LOG_POLL_S s until slzb_log_stop
  slzb_log_init
  ( while :; do slzb_log_snap >/dev/null; sleep "$LOG_POLL_S"; done ) & LOGPID=$!
}
slzb_log_stop() {   # one last copy, then report the size (an empty capture is a finding, not an error)
  [ -n "$LOGPID" ] && { kill "$LOGPID" 2>/dev/null; wait "$LOGPID" 2>/dev/null; LOGPID=""; }
  [ -n "${SLZB_LOG_FILE:-}" ] || return 0
  slzb_log_snap >/dev/null
  local n; n=$(wc -l < "$SLZB_LOG_FILE" | tr -d ' ')
  if [ "$n" = 0 ]; then log "warn: SLZB log capture is EMPTY (device log unreadable or empty; $SLZB_LOG_FILE)"
  else log "SLZB log capture: $n lines in $SLZB_LOG_FILE"; fi
  rm -f "${SLZB_LOG_SEEN:-}"
}
# download_started <uptime-min before the POST> <capture line count at the POST>: did the device start the OTA?
# Polls DL_START_S/DL_POLL_S times. Signs (any one): reboot seen (uptime lower than before), espRev already
# the new version, unreachable then reachable again, 3 unreachable reads in a row, or a NEW non-SocketServer
# device-log line matching OTA_LOG_RE. Sets DL_SIGNAL. The log pattern is a best guess: no successful OTA
# log has been seen on this device yet.
download_started() {
  local pre_up="$1" from="$2" tries i up esp bad=0 had_bad=0
  tries=$(( DL_START_S / DL_POLL_S )); [ "$tries" -ge 1 ] || tries=1
  for i in $(seq 1 "$tries"); do
    sleep "$DL_POLL_S"
    esp=$(slzb_param espRev)
    if [ "$esp" = "$OS_NEW" ]; then DL_SIGNAL="espRev already $OS_NEW"; return 0; fi
    if [ -z "$esp" ]; then bad=$((bad + 1)); had_bad=1
    else
      if [ "$had_bad" = 1 ]; then DL_SIGNAL="device unreachable, then reachable again (rebooted)"; return 0; fi
      bad=0
    fi
    if [ "$bad" -ge 3 ]; then DL_SIGNAL="device unreachable 3 reads in a row (busy or rebooting)"; return 0; fi
    up=$(slzb_uptime_min)
    if isnum "$up" && isnum "$pre_up" && [ "$up" -lt "$pre_up" ]; then DL_SIGNAL="uptime reset ($pre_up -> $up min)"; return 0; fi
    if [ -n "${SLZB_LOG_FILE:-}" ] && tail -n +"$((from + 1))" "$SLZB_LOG_FILE" 2>/dev/null \
         | grep -v 'SocketServer |' | grep -v '\[CORE OTA\] starting' | grep -Eiq "$OTA_LOG_RE"; then DL_SIGNAL="OTA line in the device log"; return 0; fi
  done
  DL_SIGNAL=""; return 1
}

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
# dev_list <min>: the topic ids (0x...) that published in the window, sorted, one per line, preceded by the line
# "@ok". Prints NOTHING when Loki is unreachable or errors (unreadable, never "no devices").
dev_list() {
  curl -s -m30 -G "localhost:${LOKI_PORT}/loki/api/v1/query" \
    --data-urlencode "query=sum by (t) (count_over_time(${STREAM} ${DEV_FILTER} | regexp \`topic .zigbee2mqtt/(?P<t>0x[0-9a-f]+)\` [${1}m]))" 2>/dev/null \
    | jq -r 'if .status == "success" then "@ok", ((.data.result // [])[] | .metric.t) else empty end' 2>/dev/null | sort -u
}
# ha_scan: Z2M devices that HA shows as completely unavailable (every state entity of the device unavailable/unknown;
# config entities select/number/button/update/text are ignored, they say nothing about liveness).
# Sets HA_UNAVAIL (ids, one per line) and HA_NAMES ("id name" lines, for the log). Returns 1 if HA is unreadable;
# the caller then continues without exclusion (a silent device is not in the Loki set anyway) and says so.
ha_scan() {
  local out; HA_UNAVAIL=""; HA_NAMES=""
  out=$("$HA_CLI" states '\.0x[0-9a-f]{16}_' 2>/dev/null) || return 1
  [ -n "$out" ] || return 1
  HA_NAMES=$(printf '%s\n' "$out" | awk '{ if (match($0, /0x[0-9a-f]{16}/)) { id=substr($0, RSTART, RLENGTH); if (!(id in nm) && match($0, /\([^)]*\)/)) { n=substr($0, RSTART+1, RLENGTH-2); sub(/ (Batterij|Spanning|Contact|Temperatuur|Vochtigheid|Bodemvochtigheid)$/, "", n); nm[id]=n } } } END { for (i in nm) print i, nm[i] }' | sort)
  HA_UNAVAIL=$(printf '%s\n' "$out" | awk '$1 !~ /^(select|number|button|update|text)\./ { if (match($0, /0x[0-9a-f]{16}/)) { id=substr($0, RSTART, RLENGTH); st=$2; if (st == "=") st=$3; seen[id]=1; if (st != "unavailable" && st != "unknown") up[id]=1 } } END { for (i in seen) if (!(i in up)) print i }' | sort)
}
dev_name() { local n; n=$(printf '%s\n' "${HA_NAMES:-}" | awk -v i="$1" '$1 == i { $1=""; sub(/^ /, ""); print; exit }'); printf '%s%s' "$1" "${n:+ ($n)}"; }
names_of() { local i out=""; for i in $1; do out="${out}${out:+, }$(dev_name "$i")"; done; printf '%s' "${out:-none}"; }
# allowed_missing <base>: how many base devices may stay silent in the canary window and still be GREEN.
# At least 1; one in six for bigger sets (battery devices report on their own schedule; 12 -> 2).
allowed_missing() { local m=$(( $(int "$1") / 6 )); [ "$m" -ge 1 ] || m=1; echo "$m"; }
# baseline_set: B_RAW (Loki ids) -> BASE_SET (without devices HA already shows unavailable) + EXCL (the ones removed),
# B_DEV = size of BASE_SET. Unreadable Loki leaves B_DEV empty.
baseline_set() {
  BASE_SET=""; EXCL=""; B_DEV=""
  [ "$(printf '%s\n' "$B_RAW" | head -1)" = "@ok" ] || return 1
  local ids; ids=$(printf '%s\n' "$B_RAW" | sed 1d | sed '/^$/d')
  EXCL=$(comm -12 <(printf '%s\n' "$ids") <(printf '%s\n' "${HA_UNAVAIL:-}" | sed '/^$/d'))
  BASE_SET=$(comm -23 <(printf '%s\n' "$ids") <(printf '%s\n' "${HA_UNAVAIL:-}" | sed '/^$/d') | sed '/^$/d')
  B_DEV=$(printf '%s' "$BASE_SET" | grep -c . || true)
}
# canary_set: C_RAW (Loki ids) -> C_DEV = base devices that reported, MISSING = those that did not.
canary_set() {
  C_DEV=""; MISSING=""
  [ "$(printf '%s\n' "$C_RAW" | head -1)" = "@ok" ] || return 1
  local ids; ids=$(printf '%s\n' "$C_RAW" | sed 1d | sed '/^$/d')
  MISSING=$(comm -23 <(printf '%s\n' "$BASE_SET") <(printf '%s\n' "$ids") | sed '/^$/d')
  C_DEV=$(( B_DEV - $(printf '%s' "$MISSING" | grep -c . || true) ))
}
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
  if [ "$(int "$C_LINES")" -ge $(( $(int "$B_LINES") * 8 / 10 )) ] && [ "$(int "$C_DEV")" -ge $(( $(int "$B_DEV") - $(allowed_missing "$B_DEV") )) ] \
     && [ "$(int "$C_INV")" = 0 ] && [ "$C_ZB" = "$ZB_FW" ]; then echo GREEN; else echo RED; fi
}
# lock_ok <chg-id>: the slot ops/locks/ha.integ.zigbee2mqtt exists and names this change (reason=<chg>, whole word).
lock_ok() { grep -Eq "reason=$1([^0-9]|$)" "$LOCK_FILE" 2>/dev/null; }
# z2m_get <0x id>: ask one device for its state the way Z2M offers it: publish zigbee2mqtt/<id>/get {"state":""}
# from inside the Z2M pod (its own broker credentials, never printed). A failure is not fatal: the device then
# simply stays silent and counts as missing. Only ever called at the end of the canary window.
z2m_get() {
  [[ "$1" =~ ^0x[0-9a-f]{16}$ ]] || { log "z2m_get: refused id"; return 1; }
  kubectl -n $NS exec deploy/$DEPLOY -c app -- node -e '
    const m=require("mqtt"),fs=require("fs"),e=process.env;
    let s=e.ZIGBEE2MQTT_CONFIG_MQTT_SERVER; if(!s){const t=fs.readFileSync("/config/configuration.yaml","utf8").match(/^\s*server:\s*(\S+)/m); s=t&&t[1].replace(/[\x27"]/g,"");}
    const c=m.connect(s,{username:e.ZIGBEE2MQTT_CONFIG_MQTT_USER,password:e.ZIGBEE2MQTT_CONFIG_MQTT_PASSWORD});
    c.on("connect",()=>c.publish("zigbee2mqtt/"+process.argv[1]+"/get",JSON.stringify({state:""}),()=>c.end()));
    c.on("error",()=>process.exit(1)); setTimeout(()=>process.exit(1),15000)' "$1" >/dev/null 2>&1 || log "z2m_get: publish for $1 failed (device counts as silent)"
  return 0
}
# probe_silent: mains devices (plugs, lamps) publish only when asked. Ask every base device not yet heard, wait,
# list again; the answers count. A dead device does not answer and stays in MISSING.
probe_silent() {
  local id n=0
  for id in $MISSING; do z2m_get "$id" && n=$((n + 1)); done
  log "canary: asked $n silent base devices for their state, waiting ${PROBE_WAIT_S}s"
  sleep "$PROBE_WAIT_S"
  loki_up || log "Loki port-forward not ready after the state requests"
  C_RAW=$(dev_list $((CANARY_MIN + PROBE_WAIT_S / 60 + 1))); canary_set
}
canary() {  # lines >= 80% of baseline, base devices reporting >= base - allowed_missing, no INVALID_PARAM, radio fw unchanged
  sleep $((CANARY_MIN * 60))
  loki_up || log "Loki port-forward not ready before the canary queries"
  C_LINES=$(dev_lines $CANARY_MIN); C_RAW=$(dev_list $CANARY_MIN); canary_set
  if [ -n "$MISSING" ]; then log "canary: heard on their own ${C_DEV:-?}/${B_DEV:-?}; silent: $(names_of "$MISSING")"; probe_silent; fi
  C_INV=$(invalid $CANARY_MIN)
  C_ZB=$(slzb_param zbRev)
  log "canary: lines=${C_LINES:-?} (base $B_LINES) devices=${C_DEV:-?} (base $B_DEV) invalid=${C_INV:-?} radio=${C_ZB:-?}"
  log "canary base devices that reported: ${C_DEV:-?}/${B_DEV:-?} (allowed missing $(allowed_missing "${B_DEV:-0}")); silent: $(names_of "$MISSING")"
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
# ota_upload <file> <sha256> <size>: the upload route, as the web UI form #esp32otaForm: multipart/form-data,
# one file field "update", POST /esp32update. The pinned SHA-256 and size are checked HERE, right before the
# curl (the file may not have changed since the preflight check). Only in --go mode; a dry run or a missing mode
# never uploads. Returns 3 (EXIT_OTA_REFUSED, nothing sent) on any check failure, 0 only on HTTP 200.
ota_upload() {
  local f="$1" sha="$2" size="$3" sz sh out body
  [ "$MODE" = "--go" ] || { log "upload NOT executed: mode is '${MODE:-none}', only --go uploads"; OTA_CODE=""; return $EXIT_OTA_REFUSED; }
  [ -f "$f" ] || { log "upload file missing: $f"; OTA_CODE=""; return $EXIT_OTA_REFUSED; }
  sz=$(wc -c < "$f" | tr -d ' '); sh=$(shasum -a 256 "$f" | cut -d' ' -f1)
  if [ "$sz" != "$size" ] || [ "$sh" != "$sha" ]; then
    log "upload file $(basename "$f") does not match the pin right before the upload: size $sz (want $size) sha256 $sh (want $sha): NOT uploaded"
    OTA_CODE=""; return $EXIT_OTA_REFUSED
  fi
  log "upload: $(basename "$f") $sz bytes, SHA-256 ${sh:0:8} matches the pin, POST /esp32update"
  out=$(curl -s -m"$UPLOAD_TIMEOUT_S" -X POST -F "update=@${f};type=application/octet-stream" -w '\n%{http_code}' "$SLZB/esp32update" 2>/dev/null)
  OTA_CODE="${out##*$'\n'}"; body="${out%$'\n'*}"; [ "$body" = "$out" ] && body=""
  body=$(printf '%s' "$body" | tr '\r\n\t' '   ' | LC_ALL=C tr -cd '[:print:]' | cut -c1-200)
  log "OTA upload reply: HTTP ${OTA_CODE:-none} body: '${body}'"
  [ "$OTA_CODE" = 200 ]
}
# ota_send <url>: the OTA command by the chosen route. Upload mode maps the pinned url to the pinned file in FWDIR.
ota_send() {
  if [ "$OTA_MODE" != upload ]; then ota_post "$1"; return; fi
  case "$1" in
    "$URL_NEW") ota_upload "$FWDIR/$(basename "$URL_NEW")" "$SHA_NEW" "$SIZE_NEW" ;;
    "$URL_OLD") ota_upload "$FWDIR/$(basename "$URL_OLD")" "$SHA_OLD" "$SIZE_OLD" ;;
    *) log "upload route: no pinned file for $1"; OTA_CODE=""; return $EXIT_OTA_REFUSED ;;
  esac
}
flash() {  # flash <url> <expected-version>: 0 on version, 1 not on version within ~10 min, 3 OTA refused,
           # 4 accepted but no sign of a download within DL_START_S (only when CHECK_DL=1, the update step)
  log "OTA -> $2"
  local pre_up from; pre_up=$(slzb_uptime_min)
  [ -n "${SLZB_LOG_FILE:-}" ] && slzb_log_snap >/dev/null   # bring the capture level, then fix the start point
  from=$( [ -n "${SLZB_LOG_FILE:-}" ] && wc -l < "$SLZB_LOG_FILE" 2>/dev/null | tr -d ' ' ); from=${from:-0}
  ota_send "$1" || return $EXIT_OTA_REFUSED
  if [ "${CHECK_DL:-0}" = 1 ]; then
    if download_started "$pre_up" "$from"; then log "download started: $DL_SIGNAL"
    else log "no sign of a download within ${DL_START_S}s after the POST"; return $EXIT_NO_DOWNLOAD; fi
  fi
  wait_version "$2"
}
wait_version() {  # wait_version <version>: read-only espRev poll, up to ~10 min; sets LAST_ESP (last read)
  sleep "$WAIT_FIRST_S"
  for _ in $(seq 1 "$WAIT_TRIES"); do
    LAST_ESP=$(slzb_param espRev)
    [ "$LAST_ESP" = "$1" ] && return 0; sleep "$WAIT_STEP_S"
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
  CHECK_DL=1 flash "$URL_NEW" "$OS_NEW"; local rc=$?
  case "$rc" in
    0) return 0 ;;
    "$EXIT_NO_DOWNLOAD")
       # The SLZB answered 200 but nothing shows it started (chg-2026-12-21-920: no connection, no reboot).
       # Do NOT restart Z2M and do NOT reflash; read the state once for the log; the EXIT trap restores the watchdog.
       # A flash may still be running: watch espRev read-only for NO_DL_WATCH_TRIES x NO_DL_WATCH_STEP_S; the log
       # copy and the watchdog mode stay as they are until the EXIT trap. The device must not lose power meanwhile.
       log "no sign of a download; a flash may STILL be running: do not power the SLZB off. Watching espRev read-only (${NO_DL_WATCH_TRIES}x${NO_DL_WATCH_STEP_S}s), log copy and watchdog mode stay"
       LAST_ESP=""
       for _ in $(seq 1 "$NO_DL_WATCH_TRIES"); do
         LAST_ESP=$(slzb_param espRev)
         if [ "$LAST_ESP" = "$OS_NEW" ]; then
           log "SLZB-OS is now $OS_NEW after all (late start): continuing the normal path"
           ops executed "{\"step\":\"ota_reply\",\"status\":\"late_start\",\"os\":\"$OS_NEW\"}"
           return 0
         fi
         sleep "$NO_DL_WATCH_STEP_S"
       done
       ops executed "{\"step\":\"ota_reply\",\"status\":\"no_download\",\"http\":\"${OTA_CODE}\",\"os\":\"${LAST_ESP:-unreadable}\",\"rollback\":\"none, Z2M not restarted\",\"note\":\"a flash may still be running after the watch; do not power the SLZB off\"}"
       stop $EXIT_NO_DOWNLOAD "SLZB answered HTTP $OTA_CODE but showed no sign of a download within ${DL_START_S}s (SLZB-OS '${LAST_ESP:-unreadable}' after the ${NO_DL_WATCH_TRIES}x${NO_DL_WATCH_STEP_S}s watch; a late flash cannot be excluded, do not power the SLZB off): Z2M NOT restarted, no reflash, no rollback; check by hand with the owner" ;;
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
# restart_step: the restart phase. GET /api2?action=4&cmd=3 (CMD_ESP_RES, pysmlight reboot()); the reply must be
# "ok". Then wait until the SLZB answers again (REBOOT_TRIES x REBOOT_STEP_S) AND its uptime is below
# REBOOT_MAX_UPTIME_MIN (it really rebooted). Returns 0 ok; EXIT_OTA_REFUSED (3) command refused, nothing changed;
# EXIT_RESTART_FAILED (5) it answered again but did not reboot; 1 never came back (state unknown).
# Never restarts Z2M itself (the caller does that only after a confirmed reboot).
restart_step() {
  local rep up i
  RS_UP_BEFORE=$(slzb_uptime_min)
  rep=$(curl -s -m10 "$SLZB/api2?action=4&cmd=3" 2>/dev/null)
  log "SLZB restart command reply: '$(printf '%s' "$rep" | tr -cd '[:print:]' | cut -c1-60)' (uptime before: ${RS_UP_BEFORE:-?} min)"
  [ "$rep" = ok ] || return $EXIT_OTA_REFUSED
  sleep "$REBOOT_STEP_S"
  for i in $(seq 1 "$REBOOT_TRIES"); do
    if [ -n "$(slzb_param espRev)" ]; then
      up=$(slzb_uptime_min)
      if isnum "$up" && isnum "$RS_UP_BEFORE" && [ "$up" -lt "$REBOOT_MAX_UPTIME_MIN" ] && [ "$up" -lt "$RS_UP_BEFORE" ]; then log "SLZB rebooted: uptime now $up min"; return 0; fi
      if isnum "$up" && [ "$i" -ge 6 ]; then log "SLZB answers but uptime is $up min: it did not reboot"; return $EXIT_RESTART_FAILED; fi
    fi
    sleep "$REBOOT_STEP_S"
  done
  return 1
}
# parse_args "$@": sets MODE CHG WINDOW OWNER_HOME; prints usage and returns 2 on any error.
parse_args() {
  MODE=""; CHG=""; WINDOW=day; OWNER_HOME=0; PHASE=update; OTA_MODE=url
  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) [ -z "$MODE" ] || { echo "$USAGE"; return 2; }; MODE=--dry-run; shift ;;
      --go)      [ -z "$MODE" ] && [ $# -ge 2 ] || { echo "$USAGE"; return 2; }; MODE=--go; CHG="$2"; shift 2 ;;
      --window)  [ $# -ge 2 ] || { echo "$USAGE"; return 2; }
                 case "$2" in day|night) WINDOW="$2" ;; *) echo "--window must be day or night"; echo "$USAGE"; return 2 ;; esac
                 shift 2 ;;
      --phase)   [ $# -ge 2 ] || { echo "$USAGE"; return 2; }
                 case "$2" in update|restart) PHASE="$2" ;; *) echo "--phase must be update or restart"; echo "$USAGE"; return 2 ;; esac
                 shift 2 ;;
      --ota-mode) [ $# -ge 2 ] || { echo "$USAGE"; return 2; }
                 case "$2" in url|upload) OTA_MODE="$2" ;; *) echo "--ota-mode must be url or upload"; echo "$USAGE"; return 2 ;; esac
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
  slzb_log_stop 2>/dev/null
  [ -n "${FWDIR:-}" ] && rm -rf "$FWDIR"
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
if [ "$MODE" = "--go" ]; then
  lock_ok "$CHG" || die "slot ops/locks/ha.integ.zigbee2mqtt is not held by $CHG (missing or another change): take the slot first, do not run two changes at once"
  log "slot ha.integ.zigbee2mqtt held by $CHG"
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
log "phase: $PHASE; ota mode: $OTA_MODE$( [ "$OTA_MODE" = upload ] && [ "$MODE" = --dry-run ] && echo " (dry run: nothing is uploaded)" ); SLZB uptime $(slzb_uptime_min) min"
if [ "$PHASE" = update ]; then
  FWDIR=$(mktemp -d "${TMPDIR:-/tmp}/wq422-fw.XXXXXX")
  fw_check "$URL_NEW" "$SHA_NEW" "$SIZE_NEW" "$FWDIR" || die "firmware $OS_NEW does not match the pinned hash/size"
  fw_check "$URL_OLD" "$SHA_OLD" "$SIZE_OLD" "$FWDIR" || die "firmware $OS_OLD does not match the pinned hash/size"
  log "firmware pinned: $OS_NEW + $OS_OLD size and SHA-256 match ($FWDIR)"
fi
PROBE=$(kubectl get --raw "/api/v1/namespaces/observability/services/prometheus-operated:9090/proxy/api/v1/query?query=min_over_time(probe_success%7Btarget_friendly%3D%22slzb-06%22%7D%5B15m%5D)" 2>/dev/null \
        | jq -r '.data.result[0].value[1] // "?"')
[ "$PROBE" = "1" ] || die "blackbox probe slzb-06 not green for 15 min ($PROBE)"
ha_scan || log "HA unavailable list unreadable: baseline taken without exclusion"
B_LINES=$(dev_lines $CANARY_MIN); B_RAW=$(dev_list $CANARY_MIN); baseline_set
log "baseline excluded (already unavailable in HA before the start, not counted): $(names_of "$EXCL")"
log "HA unavailable before the start, all: $(names_of "$HA_UNAVAIL")"
log "baseline set (${B_DEV:-?}): $(names_of "$BASE_SET")"
log "baseline: device lines ${CANARY_MIN}m=${B_LINES:-unreadable}, reporting devices ${CANARY_MIN}m=${B_DEV:-unreadable}"
baseline_ok || die "baseline not usable: radio silent or Loki unreadable; fix first, do not update"
if [ "$MODE" = "--dry-run" ]; then log "RESULT dry-run GREEN (no writes)"; exit 0; fi
ops executed "{\"step\":\"preflight\",\"phase\":\"$PHASE\",\"os\":\"$ESP\",\"radio\":\"$ZB\",\"probe\":1,\"firmware_pinned\":true,\"window\":\"$WINDOW\",\"owner_home_confirmed\":$OWNER_HOME,\"baseline_lines_30m\":$B_LINES,\"baseline_devices_30m\":$B_DEV}"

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

# ---------------------------------------------------------------- 2b. device log capture (every LOG_POLL_S s until the end)
slzb_log_start
log "SLZB log capture to $SLZB_LOG_FILE every ${LOG_POLL_S}s"

# ---------------------------------------------------------------- 3a. restart phase: SLZB restart + Z2M restart + canary
if [ "$PHASE" = restart ]; then
  ops executed "{\"step\":\"slzb_restart\",\"os\":\"$ESP\"}"
  restart_step; rc=$?
  case "$rc" in
    0) ;;
    "$EXIT_OTA_REFUSED") ops executed "{\"step\":\"slzb_restart\",\"status\":\"refused\",\"rollback\":\"none needed, nothing changed\"}"
                         stop $EXIT_OTA_REFUSED "SLZB did not accept the restart command: nothing changed, Z2M untouched" ;;
    "$EXIT_RESTART_FAILED") ops executed "{\"step\":\"slzb_restart\",\"status\":\"no_reboot\",\"rollback\":\"none, Z2M not restarted\"}"
                         stop $EXIT_RESTART_FAILED "SLZB accepted the restart but did not reboot: Z2M NOT restarted; check by hand with the owner" ;;
    *) ops executed "{\"step\":\"slzb_restart\",\"status\":\"unknown\",\"why\":\"SLZB not back within the wait\"}"
       die "SLZB did not come back after the restart within the wait: state unknown, Z2M NOT restarted; check by hand with the owner" ;;
  esac
  [ "$(radio_after_flash)" = SAME ] || die "radio firmware unreadable or changed after the SLZB restart: state unknown, check by hand with the owner"
  z2m_restart || die "Z2M rollout after the SLZB restart failed: check by hand"
  ops executed "{\"step\":\"z2m_restart\",\"os\":\"$ESP\"}"
  canary
  case "$VERDICT" in
    GREEN) ops validated "{\"status\":\"pass\",\"phase\":\"restart\",\"os\":\"$ESP\",\"radio\":\"$ZB_FW\",\"canary\":{\"lines_30m\":$C_LINES,\"baseline_lines_30m\":$B_LINES,\"devices\":$C_DEV,\"baseline_devices\":$B_DEV,\"invalid_param\":0}}"
           log "RESULT GREEN: SLZB restarted, Z2M healthy (no OS change); watchdog mode restored by the trap"; exit 0 ;;
    RED)   ops rolled_back "{\"why\":\"canary RED after the SLZB restart\",\"rollback\":\"none possible (no OS change)\"}"
           die "canary RED after the SLZB restart (lines $C_LINES/$B_LINES, devices $C_DEV/$B_DEV, invalid $C_INV, radio $C_ZB): check by hand with the owner" ;;
    *)     ops executed "{\"step\":\"canary\",\"status\":\"unknown\",\"why\":\"canary unreadable\"}"
           die "canary UNREADABLE: state unknown; check by hand with the owner" ;;
  esac
fi

# ---------------------------------------------------------------- 3. update + 4. Z2M restart + 5. canary
ops executed "{\"step\":\"ota\",\"from\":\"$OS_OLD\",\"to\":\"$OS_NEW\",\"mode\":\"$OTA_MODE\",\"url\":\"$URL_NEW\",\"sha256\":\"$SHA_NEW\"}"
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
