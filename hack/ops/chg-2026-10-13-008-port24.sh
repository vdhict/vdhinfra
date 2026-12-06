#!/usr/bin/env bash
# chg-2026-10-13-008: pin VDHPOESW01 port 24 (Mac Studio, vdhllmsrv01) to native
# CLIENT-VLAN only and block all tagged VLANs. Before: no override = UniFi default
# (native CLIENT + every VLAN tagged). Hygiene after Argus B2 on chg-2026-10-05-031.
#
#   hack/ops/chg-2026-10-13-008-port24.sh dry-run   # reads only (plus a UDM settings backup)
#   hack/ops/chg-2026-10-13-008-port24.sh execute   # gated; 2026-10-14, 01:40-05:30 Europe/Amsterdam
#
# execute refuses (exit 3, nothing changed) unless ALL of:
#   - local date 2026-10-14, time 01:40-05:30 (AGR-082: UniFi only 01:00-06:00; 30 min kept for revert)
#   - Heph's inc-2026-10-12-013 window runner is not running (waits for it, until 04:30 at most)
#   - no 'rejected' event on the chg; ops freeze does not block 'high'
#   - lock net.switch.poesw01 names the chg
#   - controller version is 10.6.106 (a moved RC version needs a changelog review first)
#   - switch is VDHPOESW01 state 1; port 24 has NO override; the only MAC on it is the Studio
#   - selftest (nc control port) + 3 consecutive green pre-checks
# A check = Studio 172.16.2.200 tcp 22 + 443 (nc), Caddy answers (api.<d> direct = 200/401),
# household-ai chat.<d> via envoy-internal = 200, HA 172.16.2.237:8123, UDM UI 200,
# dig @172.16.2.1 answers, control port 172.16.2.84:50000.
#
# Apply: PUT rest/device/<sw> with the FULL port_overrides array (+ one port-24 entry).
# Read-back (stat/device): port 24 native == CLIENT, tagged_vlan_mgmt == block_all,
# forward in {native, customize}; every other override byte-identical to the snapshot;
# switch state 1. Post: Studio still on sw_port 24 CLIENT-VLAN .200; all devices state 1;
# then 6 checks over ~3 min, all green. Any fail, signal or unexpected exit after the
# write -> PUT the exact snapshot array back (= defaults), read back, re-check.
#
# Never prints the API key. No AAAA. Deletes nothing (AGR-079). Evidence is write-once.

set -uo pipefail

MODE="${1:-dry-run}"
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-10-13-008
ACTOR=udm-engineer
RUN_DATE=2026-10-14
EXPECT_VERSION=10.6.106
UDM=https://172.16.2.1
B="${UDM}/proxy/network"
SW_MAC=94:2a:6f:94:ff:b4
SW_ID=67ffd8c029d77163da631569
PORT=24
CLIENT_NET=5e9afa144edb2e02cf522ef5
STUDIO_MAC=9c:76:0e:3b:bc:08
STUDIO_IP=172.16.2.200
HA=172.16.2.237
ENVOY_INT=172.16.2.241
DOMAIN=bluejungle.net
CONTROL_HOST=172.16.2.84
CONTROL_PORT=50000
HEPH_RUNNER=inc-2026-10-12-013-window.sh
RUN="$(date -u +%Y%m%dT%H%M%SZ)-${MODE}"
EV="${REPO}/ops/evidence/${CHG}-port24"
RAW="/Users/sheijden/Code/homelab-migration/config/udm-backups/${CHG}-raw"
LOG="${EV}/${RUN}-run.log"
DONE_MARKER="${EV}/DONE-executed-ok"
HANDOFF_DIR="${HOME}/mypka-handoff/${RUN_DATE}"
STATE=init
PRE_OVR=""

mkdir -p "${EV}" "${RAW}"
chmod 700 "${RAW}"
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH}"
cd "${REPO}" || exit 2
KEY="$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)"

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "${LOG}"; }
ev()  { "${REPO}/ops/ops" change event "${CHG}" "$1" --actor "${ACTOR}" --payload-json "$2" >>"${LOG}" 2>&1; }
api() { curl -sk --max-time 20 -H "X-API-KEY: ${KEY}" -H 'Content-Type: application/json' "$@"; }
sw()  { api "${B}/api/s/default/stat/device" | jq -c --arg m "${SW_MAC}" '.data[] | select(.mac==$m)'; }

handoff() { # $1 = result word, $2 = text
  mkdir -p "${HANDOFF_DIR}"
  local f="${HANDOFF_DIR}/$(date +%H%M%S)-hermod-${CHG}-port24-$1.md"
  { echo "# ${CHG} Studio port 24 pin: $1"; echo; echo "$2"; echo; echo "Run log: ${LOG#${REPO}/}"; echo; echo "-- Hermod (unattended runner)"; } >"${f}"
  log "HANDOFF ${f}"
}

# ---------- checks ----------------------------------------------------------
check() {
  local rc=0 line="" p c d
  for p in 22 443; do
    if nc -z -G 3 "${STUDIO_IP}" "${p}" >/dev/null 2>&1; then line+="studio:${p}=open "; else line+="studio:${p}=CLOSED "; rc=1; fi
  done
  c="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 6 --resolve "api.${DOMAIN}:443:${STUDIO_IP}" "https://api.${DOMAIN}/")"
  case "${c}" in 200|401) line+="caddy(api direct)=${c} ";; *) line+="caddy(api direct)=BAD(${c}) "; rc=1;; esac
  c="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 8 --resolve "chat.${DOMAIN}:443:${ENVOY_INT}" "https://chat.${DOMAIN}/")"
  if [ "${c}" = 200 ]; then line+="household-ai(chat via envoy)=200 "; else line+="household-ai(chat via envoy)=BAD(${c}) "; rc=1; fi
  if nc -z -G 3 "${HA}" 8123 >/dev/null 2>&1; then line+="ha:8123=open "; else line+="ha:8123=CLOSED "; rc=1; fi
  c="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 "${UDM}/")"
  if [ "${c}" = 200 ]; then line+="udm-ui=200 "; else line+="udm-ui=BAD(${c}) "; rc=1; fi
  d="$(dig @172.16.2.1 "chat.${DOMAIN}" A +short +time=2 +tries=2 2>/dev/null | tail -1)"
  if [ -n "${d}" ]; then line+="dns=${d} "; else line+="dns=NONE "; rc=1; fi
  if nc -z -G 3 "${CONTROL_HOST}" "${CONTROL_PORT}" >/dev/null 2>&1; then line+="control=open"; else line+="control=CLOSED"; rc=1; fi
  log "CHECK rc=${rc} ${line}"
  return "${rc}"
}

green_streak() { # $1 needed, $2 max attempts, 15 s apart
  local streak=0 i
  for i in $(seq 1 "$2"); do
    if check; then streak=$((streak + 1)); else streak=0; fi
    [ "${streak}" -ge "$1" ] && return 0
    sleep 15
  done
  return 1
}

# Studio still where it was: wired, port 24, CLIENT-VLAN, .200
studio_placement() {
  local s
  s="$(api "${B}/api/s/default/stat/sta" | jq -c --arg m "${STUDIO_MAC}" '.data[] | select(.mac==$m) | {ip,network,sw_mac,sw_port,is_wired}')"
  log "STUDIO ${s:-absent}"
  [ "$(jq -r '.ip' <<<"${s}")" = "${STUDIO_IP}" ] && [ "$(jq -r '.network' <<<"${s}")" = CLIENT-VLAN ] \
    && [ "$(jq -r '.sw_mac' <<<"${s}")" = "${SW_MAC}" ] && [ "$(jq -r '.sw_port' <<<"${s}")" = "${PORT}" ]
}

devices_ok() {
  local d
  d="$(api "${B}/api/s/default/stat/device" | jq -c '[.data[] | .state] | {n:length, ok:(map(select(.==1))|length)}')"
  log "DEVICES ${d}"
  [ "$(jq -r '.n' <<<"${d}")" = "$(jq -r '.ok' <<<"${d}")" ] && [ "$(jq -r '.n' <<<"${d}")" -ge 16 ]
}

# ---------- snapshot --------------------------------------------------------
snapshot() { # $1 label
  local j="${RAW}/${RUN}-$1-switch.json"
  sw >"${j}"
  jq '{name,state,cfgversion,port_overrides, port24:(.port_table[] | select(.port_idx==24) | {port_idx,up,speed,forward,op_mode,stp_state,mac_table_count,native_networkconf_id,tagged_vlan_mgmt})}' "${j}" >"${EV}/${RUN}-$1-switch-ports.json"
}

udm_backup() {
  local url out
  url="$(api -X POST "${B}/api/s/default/cmd/backup" -d '{"cmd":"backup","days":0}' | jq -r '.data[0].url // empty')"
  [ -n "${url}" ] || { log "BACKUP FAIL: no url from cmd/backup"; return 1; }
  out="/Users/sheijden/Code/homelab-migration/config/udm-backups/udm-pre-${CHG}-${EXPECT_VERSION}-${RUN}.unf"
  api -o "${out}" "${B}${url}" || { log "BACKUP FAIL: download"; return 1; }
  [ "$(wc -c <"${out}" | tr -d ' ')" -gt 100000 ] || { log "BACKUP FAIL: file too small"; return 1; }
  log "BACKUP ok ${out##*/} bytes=$(wc -c <"${out}" | tr -d ' ') sha256=$(shasum -a 256 "${out}" | cut -c1-64)"
}

# ---------- gates -----------------------------------------------------------
gate() {
  local fail=0 hm mins rej s ver cnt
  hm="$(TZ=Europe/Amsterdam date +%H%M)"; mins=$((10#${hm:0:2} * 60 + 10#${hm:2:2}))
  if [ "$(TZ=Europe/Amsterdam date +%F)" = "${RUN_DATE}" ] && [ "${mins}" -ge 100 ] && [ "${mins}" -le 330 ]; then log "GATE time ok (${RUN_DATE} ${hm})"; else log "GATE time FAIL ($(TZ=Europe/Amsterdam date +%F) ${hm}; need ${RUN_DATE} 01:40-05:30)"; fail=1; fi
  rej="$(jq -r --arg c "${CHG}" 'select(.chg==$c and .event=="rejected") | .ts' ops/changes.jsonl | tail -1)"
  if [ -z "${rej}" ]; then log "GATE not-rejected ok"; else log "GATE FAIL: rejected at ${rej}"; fail=1; fi
  if "${REPO}/ops/ops" freeze status 2>&1 | grep -E "blocks=.*'high'" >/dev/null; then log "GATE freeze FAIL"; fail=1; else log "GATE freeze ok"; fi
  if grep -q "${CHG}" ops/locks/net.switch.poesw01 2>/dev/null; then log "GATE lock ok"; else log "GATE lock net.switch.poesw01 FAIL"; fail=1; fi
  ver="$(api "${B}/integration/v1/info" | jq -r '.applicationVersion // empty')"
  if [ "${ver}" = "${EXPECT_VERSION}" ]; then log "GATE controller ${ver} ok"; else log "GATE controller FAIL (${ver:-unreachable}, expected ${EXPECT_VERSION})"; fail=1; fi
  s="$(sw)"
  if [ "$(jq -r '._id' <<<"${s}")" = "${SW_ID}" ] && [ "$(jq -r '.state' <<<"${s}")" = 1 ]; then log "GATE switch VDHPOESW01 state 1 ok"; else log "GATE switch FAIL"; fail=1; fi
  cnt="$(jq --argjson p "${PORT}" '[.port_overrides[] | select(.port_idx==$p)] | length' <<<"${s}")"
  if [ "${cnt}" = 0 ]; then log "GATE port ${PORT} has no override ok"; else log "GATE port ${PORT} already has an override: $(jq -c --argjson p "${PORT}" '.port_overrides[] | select(.port_idx==$p) | {forward,native_networkconf_id,tagged_vlan_mgmt}' <<<"${s}")"; fail=1; fi
  cnt="$(jq --argjson p "${PORT}" '.port_table[] | select(.port_idx==$p) | .mac_table_count' <<<"${s}")"
  if [ "${cnt}" = 1 ] && studio_placement; then log "GATE port ${PORT} carries only the Studio ok"; else log "GATE port ${PORT} mac_table_count=${cnt} or Studio misplaced FAIL"; fail=1; fi
  return "${fail}"
}

# ---------- apply / verify / revert -----------------------------------------
target_entry() {
  jq -nc --argjson p "${PORT}" --arg n "${CLIENT_NET}" '{
    port_idx:$p, name:"Port 24", setting_preference:"auto",
    forward:"native", native_networkconf_id:$n, tagged_vlan_mgmt:"block_all",
    poe_mode:"auto", autoneg:true, isolation:false, port_security_enabled:false,
    port_security_mac_address:[], egress_rate_limit_kbps_enabled:false,
    stp_port_mode:true, stp_bpdu_guard_enabled:false, stp_edge_state:"auto",
    lldpmed_enabled:true, port_keepalive_enabled:false, voice_networkconf_id:"",
    multicast_router_mode:"NONE", dot1x_ctrl:"force_authorized", dot1x_idle_timeout:300}'
}

put_overrides() { # $1 = JSON array; prints http code
  api -o "${EV}/${RUN}-put-$2-response.json" -w '%{http_code}' -X PUT "${B}/api/s/default/rest/device/${SW_ID}" \
    -d "$(jq -nc --argjson o "$1" '{port_overrides:$o}')"
}

others_of() { jq -cS --argjson p "${PORT}" '[.[] | select(.port_idx!=$p)] | sort_by(.port_idx)' <<<"$1"; }

readback_applied() {
  local s o e f n t
  s="$(sw)"; o="$(jq -c '.port_overrides' <<<"${s}")"
  e="$(jq -c --argjson p "${PORT}" '.[] | select(.port_idx==$p)' <<<"${o}")"
  [ -n "${e}" ] || e='{}'
  jq -S . <<<"${e}" >"${EV}/${RUN}-readback-port24.json"
  f="$(jq -r '.forward // empty' <<<"${e}")"; n="$(jq -r '.native_networkconf_id // empty' <<<"${e}")"; t="$(jq -r '.tagged_vlan_mgmt // empty' <<<"${e}")"
  log "READBACK port24 forward=${f} native=${n} tagged_vlan_mgmt=${t} excluded=$(jq -c '.excluded_networkconf_ids' <<<"${e}")"
  [ "$(others_of "${o}")" = "$(others_of "${PRE_OVR}")" ] || { log "READBACK other overrides CHANGED"; return 1; }
  [ "${n}" = "${CLIENT_NET}" ] && [ "${t}" = block_all ] && { [ "${f}" = native ] || [ "${f}" = customize ]; } || return 1
  log "READBACK ok (other $(jq length <<<"${PRE_OVR}") overrides identical)"
}

readback_reverted() {
  local o
  o="$(sw | jq -c '.port_overrides')"
  [ "$(jq -cS 'sort_by(.port_idx)' <<<"${o}")" = "$(jq -cS 'sort_by(.port_idx)' <<<"${PRE_OVR}")" ]
}

revert() {
  local why="$1" code i ok=1
  STATE=reverting
  log "REVERT start: ${why}"
  for i in 1 2 3; do
    code="$(put_overrides "${PRE_OVR}" "revert${i}")"
    log "REVERT PUT attempt ${i} http=${code}"
    sleep 10
    if readback_reverted; then ok=0; break; fi
  done
  snapshot "after-revert"
  if [ "${ok}" = 0 ]; then log "REVERT read-back ok: port_overrides == snapshot (port 24 back to defaults)"; else log "REVERT read-back MISMATCH"; fi
  sleep 30
  if green_streak 2 12; then log "REVERT checks green"; else log "REVERT checks STILL RED"; ok=1; fi
  ev rolled_back "{\"why\":\"${why}\",\"revert_readback_ok\":$([ "${ok}" = 0 ] && echo true || echo false),\"run\":\"${RUN}\",\"log\":\"${LOG#${REPO}/}\"}"
  if [ "${ok}" = 0 ]; then
    handoff rolled-back "Rolled back to the UniFi defaults (no port-24 override): ${why}. Read-back matches the pre-change snapshot and the checks are green. Nothing left changed."
  else
    handoff ROLLBACK-INCOMPLETE "NEEDS ACTION: ${why}. Revert read-back or post-checks NOT clean. Restore: UniFi UI > VDHPOESW01 > Port 24 > reset to default profile (native Default, Allow All). Backup taken before the write is listed in the log."
  fi
  STATE=rolled_back
}

on_exit() { if [ "${STATE}" = "applied_unverified" ]; then revert "runner exited unexpectedly after the write"; fi; }
trap on_exit EXIT
trap 'log "signal received"; exit 4' INT TERM HUP

# ---------- main ------------------------------------------------------------
log "RUN ${RUN} mode=${MODE} chg=${CHG}"
if [ "${MODE}" = "execute" ] && [ -e "${DONE_MARKER}" ]; then log "already done ($(cat "${DONE_MARKER}"))"; exit 0; fi

nc -z -G 3 "${CONTROL_HOST}" "${CONTROL_PORT}" >/dev/null 2>&1 || { log "SELFTEST FAIL: control port unreachable (macOS local-network block?)"; exit 3; }
log "SELFTEST ok"

if [ "${MODE}" = "execute" ]; then
  while pgrep -f "${HEPH_RUNNER}" >/dev/null 2>&1; do
    if [ "$(TZ=Europe/Amsterdam date +%H%M)" -ge 0430 ]; then log "Heph's runner still running at 04:30; no change made"; handoff not-run "Not run: Heph's inc-2026-10-12-013 runner was still active at 04:30. Nothing changed."; exit 3; fi
    log "WAIT: ${HEPH_RUNNER} still running"; sleep 30
  done
  log "SERIALISE ok: no ${HEPH_RUNNER} process"
  gate || { log "GATES not met; no change made"; handoff not-run "Not run: a gate failed (see log). Nothing changed."; exit 3; }
else
  gate; log "DRY-RUN: gate result above is informational"
fi

snapshot "pre"
PRE_OVR="$(jq -c '.port_overrides' "${RAW}/${RUN}-pre-switch.json")"
log "PRE port_overrides count=$(jq length <<<"${PRE_OVR}")"
udm_backup || { log "no backup; no change made"; [ "${MODE}" = execute ] && handoff not-run "Not run: UDM backup failed. Nothing changed."; exit 3; }

log "PREFLIGHT: 3 consecutive green checks (max 3 min)"
if ! green_streak 3 12; then log "PREFLIGHT red; no change made"; [ "${MODE}" = execute ] && handoff not-run "Not run: pre-checks red. Nothing changed."; exit 3; fi
studio_placement || { log "Studio placement unexpected; no change made"; exit 3; }
devices_ok || { log "devices not all state 1; no change made"; exit 3; }

NEW_OVR="$(jq -c --argjson t "$(target_entry)" '. + [$t]' <<<"${PRE_OVR}")"
jq -S --argjson p "${PORT}" '.[] | select(.port_idx==$p)' <<<"${NEW_OVR}" >"${EV}/${RUN}-intended-port24.json"
if [ "${MODE}" != "execute" ]; then log "DRY-RUN would PUT port_overrides (count $(jq length <<<"${NEW_OVR}")); intended port 24 entry in ${RUN}-intended-port24.json"; log "DRY-RUN complete; no switch write"; exit 0; fi

STATE=applied_unverified
CODE="$(put_overrides "${NEW_OVR}" apply)"
log "APPLY PUT http=${CODE}"
ev executed "{\"action\":\"PUT rest/device ${SW_ID} port_overrides + port 24 {native CLIENT-VLAN, tagged_vlan_mgmt block_all}\",\"http\":\"${CODE}\",\"run\":\"${RUN}\"}"
[ "${CODE}" = 200 ] || { revert "PUT returned ${CODE}"; exit 1; }

ok=1
for i in $(seq 1 9); do sleep 10; if readback_applied; then ok=0; break; fi; done
[ "${ok}" = 0 ] || { snapshot "readback-fail"; revert "read-back did not match intent within 90 s (silent drop?)"; exit 1; }

log "PROVISION: wait for switch state 1 and port 24 up (max 3 min)"
ok=1
for i in $(seq 1 18); do
  s="$(sw)"
  if [ "$(jq -r '.state' <<<"${s}")" = 1 ] && [ "$(jq -r '.port_table[] | select(.port_idx==24) | .up' <<<"${s}")" = true ]; then ok=0; break; fi
  sleep 10
done
snapshot "post"
[ "${ok}" = 0 ] || { revert "switch not back to state 1 / port 24 not up within 3 min"; exit 1; }

sleep 20
studio_placement || { revert "Studio no longer on port 24 CLIENT-VLAN .200"; exit 1; }
devices_ok || { revert "not all UniFi devices state 1 after the write"; exit 1; }
log "POST: 6 consecutive green checks (~90 s), max 4 min"
green_streak 6 16 || { revert "post-checks red"; exit 1; }
readback_applied || { revert "override changed during post-checks"; exit 1; }

STATE=validated
ev validated "{\"readback\":\"port 24 native CLIENT-VLAN, tagged_vlan_mgmt block_all, other overrides identical\",\"post_checks\":\"studio 22/443 open, Caddy api direct 200/401, chat via envoy-internal 200, HA 8123, UDM UI 200, dig, control port; Studio still sw_port 24 CLIENT-VLAN .200; all devices state 1\",\"evidence_dir\":\"${EV#${REPO}/}\",\"run\":\"${RUN}\"}"
echo "${RUN}" >"${DONE_MARKER}"
handoff done "Done. VDHPOESW01 port 24 now native CLIENT-VLAN only, tagged VLANs blocked. Read-back matches intent; Studio LAN (22/443), Caddy and household-ai chat all green after the change. Lock net.switch.poesw01 still held for close-out."
log "DONE ok"
exit 0
