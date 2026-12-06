#!/usr/bin/env bash
# chg-2026-11-04-001 step B (night 04->05-11, launchd com.sander.atlas-chg-2026-11-04-001, 01:37 local).
# Measured 04-11 04:29Z: with VDHPRINT's iot_channel_lock off the ch-11 PUT was still refused
# (api.err.RadioChannelLockedByIot), so VDHIOT's channel lock is the blocker: VDHIOT (enhanced IoT, channel + DTIM
# lock) broadcasts on all six APs and pins every 2.4 GHz radio to one channel. Smallest change: VDHIOT on the five
# other APs only (its lock stays for them), AP04 keeps VDHPRINT + VDHFEMFLEX. AP04 had 0 VDHIOT clients.
# Canary + auto-rollback: stop if AP04 has VDHIOT clients; after the WLAN change the house-wide VDHIOT client count
# must come back to >= before-1 within 10 min, else VDHIOT goes back to All APs. Then the ch-11 script (own readback
# + rollback to 6); if that fails VDHIOT goes back to All APs too. One handoff to Larry, silent (AGR-074).
# Rerun night 05->06-11 (Larry 052130): the 05-11 run stopped on a Fluidd download timeout before any ch-11 PUT;
# the download is now a report only. Fluidd is also measured before the VDHIOT change, to see if that change slows U1.
# Step B (Larry 052658, night 07->08-11): the 07-11 run took VDHIOT off AP04 (canary ok) and ch 11 was still refused
# (api.err.RadioChannelLockedByIot); on 04-11 VDHPRINT's lock off alone was refused too. Measured 07-11 04:27Z: the only
# WLANs on AP04 with iot_channel_lock are VDHIOT (all APs) and VDHPRINT (AP04 only); no device, radio or site setting
# carries a lock. So both must go: after the VDHIOT canary, VDHPRINT iot_channel_lock=false (enhanced_iot and DTIM
# lock stay; other fields hashed before/after), then ch 11. Any failure restores VDHPRINT's lock, then VDHIOT.
# Step B rerun (Larry 053007, night 08->09-11): on 08-11 the lock-off and the ch-11 PUT went through, but re-provisioning
# VDHPRINT made U1 fall back to its saved SSID VDHFEMFLEX (client VLAN) and it stayed there, also after the rollback;
# Atlas kicked it back to VDHPRINT at 04:31Z. Now: U1 (by MAC) must be on VDHPRINT with Fluidd 200 BEFORE any change;
# after the lock-off the run waits up to 600 s for U1 (one kick-sta at 180 s if it sits on another SSID) before ch 11
# (which waits the same way), and every rollback ends with the same wait, so U1 is back on VDHPRINT when the run ends.
#   chg-2026-11-04-001-ap04-vdhiot-night.sh [--dry-run|run|rollback]
set -uo pipefail
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
DIR=$(cd "$(dirname "$0")" && pwd)
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-04-001
VDHIOT=   # wlanconf id of SSID VDHIOT, looked up by name (11.0.99 migrated ids; was 654a0527...), see below
ALL_APS=   # 06-11: 11.0.99 migrated AP group ids to UUIDs (was 5fcace58...); looked up live, see all_aps()
GROUP_NAME=VDHIOT-zonder-AP04
FIVE='["84:78:48:c8:65:43","78:8a:20:8c:56:e5","80:2a:a8:d3:07:b4","68:d7:9a:4d:ac:52","80:2a:a8:d3:07:8a"]'
AP04=e0:63:da:39:3b:52
B=https://172.16.2.1/proxy/network
K=$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)
RUN_DATE=${RUN_DATE:-20261109}
PRINT=6ae4939883cbbf8f2e23be44   # wlanconf id of VDHPRINT, re-checked by name below (ids may migrate)
# 06-11: the 06-11 01:37 run met a controller that had auto-upgraded to Network 11.0.99 / UniFi OS 6.0.17 and
# started 00:25:48Z; its reads had no "data" and the stop line wrongly said "AP04 has VDHIOT clients (?)". Now a read
# error is its own stop (read failed <http>), and the run refuses a controller that is fresh (< MIN_UP s) or on a
# version nobody reviewed (CTRL_VERSION_OK, set after the changelog check).
CTRL_VERSION_OK=${CTRL_VERSION_OK:-11.0.99}
MIN_UP=${MIN_UP:-1800}
STATE="$HOME/.local/state/atlas-$CHG"; mkdir -p "$STATE"
api() { curl -sk --max-time 20 -H "X-API-KEY: $K" -H 'Content-Type: application/json' "$@"; }
jget() { # <path>: body on stdout if HTTP 200 and JSON with "data" (or a list); else "<http>" in $STATE/last-read, exit 1
  local code; code=$(curl -sk --max-time 20 -o "$STATE/body" -w '%{http_code}' -H "X-API-KEY: $K" "$B/$1") || code="curl-$?"
  if [ "$code" = 200 ] && python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));sys.exit(0 if isinstance(d,list) or "data" in d else 1)' "$STATE/body" 2>/dev/null
  then cat "$STATE/body"; else echo "http $code, ${1%%\?*}" > "$STATE/last-read"; return 1; fi; }
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
iot_count() { jget api/s/default/stat/sta | python3 -c 'import json,sys;print(sum(c.get("essid")=="VDHIOT" for c in json.load(sys.stdin)["data"]))' 2>/dev/null || echo readfail; }
ap04_iot() { jget api/s/default/stat/device | python3 -c '
import json,sys
for d in json.load(sys.stdin)["data"]:
  if d.get("mac")==sys.argv[1]:
    v=[x.get("num_sta",0) for x in d.get("vap_table",[]) if x.get("essid")=="VDHIOT"]; print(v[0] if v else "absent")' "$AP04" 2>/dev/null || echo readfail; }
iot_group() { jget "api/s/default/rest/wlanconf/$VDHIOT" | python3 -c 'import json,sys;w=json.load(sys.stdin)["data"][0];print(w.get("ap_group_mode"),",".join(w.get("ap_group_ids",[])),"lock=%s"%w.get("iot_channel_lock"))' 2>/dev/null || echo readfail; }
ctrl() { # prints "<version> <uptime s>" or readfail
  jget api/s/default/stat/sysinfo | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"][0];print(d.get("version"),int(d.get("uptime") or 0))' 2>/dev/null || echo readfail; }
readfail() { echo "stop: read failed ($(cat "$STATE/last-read" 2>/dev/null || echo unknown)); nothing changed"; }
put_iot() { # <mode> <group id>: one-field-pair body (legacy rest/ PUT merges)
  api -X PUT -d "{\"ap_group_mode\":\"$1\",\"ap_group_ids\":[\"$2\"]}" "$B/api/s/default/rest/wlanconf/$VDHIOT" | python3 -c 'import json,sys;m=json.load(sys.stdin)["meta"];print(m["rc"],m.get("msg",""))' || echo "error unparsed"; }
group_id() { # id of $GROUP_NAME, "" if absent, readfail on a failed read (Hermod 06-11: a 500 must not lead to a duplicate POST)
  jget v2/api/site/default/apgroups | python3 -c '
import json,sys
g=[x["_id"] for x in json.load(sys.stdin) if x.get("name")==sys.argv[1]]; print(g[0] if len(g)==1 else ("dup" if g else ""))' "$GROUP_NAME" 2>/dev/null || echo readfail; }
js_report() { local a; a=$(curl -s --max-time 10 http://172.16.7.10/ | grep -oE 'src="[^"]+\.js"' | head -1 | sed -E 's/src="\.?\/?([^"]+)"/\1/'); curl -s -o /dev/null --max-time 60 -w '%{http_code} %{time_total}s %{speed_download}B/s %{size_download}B' "http://172.16.7.10/$a"; echo " rc=$?"; }
all_aps() { # id of the built-in "All APs" group (attr_hidden_id default), or empty
  jget v2/api/site/default/apgroups | python3 -c '
import json,sys
g=[x["_id"] for x in json.load(sys.stdin) if x.get("attr_hidden_id")=="default" and x.get("name")=="All APs"]; print(g[0] if len(g)==1 else "")' 2>/dev/null; }
print_lock() { jget "api/s/default/rest/wlanconf/$PRINT" | python3 -c 'import json,sys;w=json.load(sys.stdin)["data"][0];print(w.get("name"),"lock=%s"%w.get("iot_channel_lock"))' 2>/dev/null || echo readfail; }
print_hash() { # sha of VDHPRINT minus iot_channel_lock: proves the one-field PUT changed nothing else (passphrase never printed)
  jget "api/s/default/rest/wlanconf/$PRINT" | python3 -c 'import json,sys,hashlib;w=json.load(sys.stdin)["data"][0];print(hashlib.sha256(json.dumps({k:v for k,v in w.items() if k!="iot_channel_lock"},sort_keys=True).encode()).hexdigest()[:12])' 2>/dev/null || echo readfail; }
set_print_lock() { api -X PUT -d "{\"iot_channel_lock\":$1}" "$B/api/s/default/rest/wlanconf/$PRINT" | python3 -c 'import json,sys;m=json.load(sys.stdin)["meta"];print(m["rc"],m.get("msg",""))' || echo "error unparsed"; }
U1_MAC=40:d9:5a:7d:2e:06
u1() { jget api/s/default/stat/sta | python3 -c '
import json,sys
c=[x for x in json.load(sys.stdin)["data"] if x.get("mac")==sys.argv[1]]; print("%s %s %s" % (c[0].get("essid"),c[0].get("ap_mac"),c[0].get("ip")) if c else "absent")' "$U1_MAC" 2>/dev/null || echo readfail; }
u1_http() { curl -s -o /dev/null --max-time 10 -w '%{http_code}' http://172.16.7.10/ || true; }
kick_u1() { api -X POST -d "{\"cmd\":\"kick-sta\",\"mac\":\"$U1_MAC\"}" "$B/api/s/default/cmd/stamgr" | python3 -c 'import json,sys;print(json.load(sys.stdin)["meta"]["rc"])' || echo error; }
wait_u1() { # up to 600 s for U1 on VDHPRINT + Fluidd 200; one kick-sta at 180 s if U1 sits on another SSID
  local i p kicked=0
  for i in $(seq 1 40); do
    sleep 15; p=$(u1)
    if [[ "$p" == VDHPRINT* ]] && [ "$(u1_http)" = 200 ]; then echo "U1 ok after $((i*15)) s: $p"; return 0; fi
    if [ "$kicked" = 0 ] && [ $((i*15)) -ge 180 ] && [[ "$p" != VDHPRINT* ]] && [ "$p" != absent ] && [ "$p" != readfail ]; then
      echo "U1 on ${p%% *} after $((i*15)) s: kick-sta $(kick_u1)"; kicked=1; fi
  done
  echo "U1 not back after 600 s: $p, http $(u1_http)"; return 1
}
restore_print() { echo "restore VDHPRINT iot_channel_lock=true: $(set_print_lock true)"; sleep 5; echo "after: $(print_lock)"; wait_u1 || true; }
restore() { [ -n "$ALL_APS" ] || ALL_APS=$(all_aps); echo "restore VDHIOT to All APs ($ALL_APS): $(put_iot all "$ALL_APS")"; sleep 60; echo "after restore: $(iot_group); VDHIOT clients $(iot_count)"; }

VDHIOT=$(jget api/s/default/rest/wlanconf | python3 -c '
import json,sys
w=[x["_id"] for x in json.load(sys.stdin)["data"] if x.get("name")=="VDHIOT"]; print(w[0] if len(w)==1 else "")' 2>/dev/null || true)
[ -n "$VDHIOT" ] || { echo "stop: VDHIOT wlan id not readable ($(cat "$STATE/last-read" 2>/dev/null)); nothing changed"; exit 2; }
MODE=${1:---dry-run}
echo "before: VDHIOT $(iot_group); clients $(iot_count); on AP04 $(ap04_iot)"
case "$MODE" in
  --dry-run) echo "dry run: would create AP group $GROUP_NAME (5 APs, existing id: '$(group_id)'), PUT VDHIOT groups, VDHPRINT lock off ($(print_lock), hash $(print_hash)), then ch-11"; exit 0 ;;
  rollback) restore_print; restore; event executed '{"step":"manual rollback VDHPRINT lock on, VDHIOT All APs"}'; exit 0 ;;
  run) ;;
  *) echo "usage: $0 [--dry-run|run|rollback]" >&2; exit 64 ;;
esac
[ -e "$STATE/done-$RUN_DATE" ] && { echo "already done: $(cat "$STATE/done-$RUN_DATE")"; exit 0; }
[ "$(date +%Y%m%d)" = "$RUN_DATE" ] || { echo "only the night of $RUN_DATE; not running"; exit 0; }
h=$(date +%H); [ "$h" -ge 1 ] && [ "$h" -lt 6 ] || { echo "refused: outside 01:00-06:00" >&2; exit 75; }

run() {
  read -r ver up < <(ctrl)
  [ "$ver" = readfail ] && { readfail; return 2; }
  [ "$ver" = "$CTRL_VERSION_OK" ] || { echo "stop: controller version $ver not reviewed (expected $CTRL_VERSION_OK); nothing changed"; return 2; }
  [ "$up" -ge "$MIN_UP" ] || { echo "stop: controller up only ${up}s (< ${MIN_UP}s, restart or upgrade); nothing changed"; return 2; }
  ALL_APS=$(all_aps); [ -n "$ALL_APS" ] || { echo "stop: no unique All APs group (rollback target unknown); nothing changed"; return 2; }
  [ "$(iot_group)" = "all $ALL_APS lock=True" ] || { echo "stop: VDHIOT is not on All APs ($(iot_group)); nothing changed"; return 2; }
  [ "$(print_lock)" = "VDHPRINT lock=True" ] || { echo "stop: VDHPRINT not as expected ($(print_lock)); nothing changed"; return 2; }
  a=$(ap04_iot); [ "$a" = readfail ] && { readfail; return 2; }
  [ "$a" = 0 ] || { echo "stop: AP04 has VDHIOT clients ($a); nothing changed"; return 2; }
  pre=$(iot_count); [ "$pre" = readfail ] && { readfail; return 2; }
  [ "$pre" -ge 1 ] || { echo "stop: VDHIOT count is $pre"; return 2; }
  p=$(u1); h=$(u1_http); echo "U1 before any change: $p, fluidd http $h"
  [[ "$p" == VDHPRINT* ]] && [ "$h" = 200 ] || { echo "stop: U1 not on VDHPRINT with Fluidd 200 before the change; nothing changed"; return 2; }
  echo "fluidd js before VDHIOT change (report only): $(js_report)"
  gid=$(group_id)
  [ "$gid" = readfail ] && { readfail; return 2; }
  [ "$gid" = dup ] && { echo "stop: more than one AP group $GROUP_NAME; nothing changed"; return 2; }
  if [ -z "$gid" ]; then
    api -X POST -d "{\"name\":\"$GROUP_NAME\",\"device_macs\":$FIVE}" "$B/v2/api/site/default/apgroups" >/dev/null; sleep 2; gid=$(group_id)
  fi
  [ -n "$gid" ] || { echo "stop: AP group not created"; return 2; }
  echo "AP group $GROUP_NAME $gid"
  echo "PUT VDHIOT groups: $(put_iot groups "$gid")"; sleep 5; echo "readback: $(iot_group)"
  event executed "{\"step\":\"VDHIOT off AP04\",\"group\":\"$gid\",\"iot_before\":$pre}"
  ok=0
  for _ in $(seq 1 20); do sleep 30; n=$(iot_count); a=$(ap04_iot)
    if [ "$n" -ge $((pre-1)) ] 2>/dev/null && [ "$a" = absent ]; then ok=1; break; fi; done   # readfail = not yet ok
  echo "canary: VDHIOT clients $n (before $pre), AP04 VDHIOT $a"
  [ "$ok" = 1 ] || { echo "canary failed; rolling back"; restore; event rolled_back '{"step":"canary VDHIOT"}'; return 1; }
  h0=$(print_hash); [ "$h0" = readfail ] && { readfail; echo "rolling back VDHIOT"; restore; return 1; }
  echo "set VDHPRINT iot_channel_lock=false: $(set_print_lock false)"; sleep 5; echo "readback: $(print_lock)"
  h1=$(print_hash); echo "VDHPRINT other fields $h0 -> $h1"
  [ "$(print_lock)" = "VDHPRINT lock=False" ] && [ "$h0" = "$h1" ] || { echo "VDHPRINT readback wrong; rolling back"; restore_print; restore; event rolled_back '{"step":"VDHPRINT lock readback"}'; return 1; }
  event executed '{"step":"VDHPRINT iot_channel_lock off (enhanced_iot, DTIM lock stay)"}'
  wait_u1 || { echo "U1 did not return after the lock-off; rolling back"; restore_print; restore; event rolled_back '{"step":"U1 not back after VDHPRINT lock-off"}'; return 1; }
  bash "$DIR/chg-2026-11-02-003-ap04-ch11.sh" run; rc=$?
  [ "$rc" = 0 ] || { echo "ch 11 failed (rc=$rc); rolling back VDHPRINT lock and VDHIOT"; restore_print; restore; event rolled_back '{"step":"ch11 failed, VDHPRINT lock on, VDHIOT All APs"}'; return 1; }
  echo "after: VDHIOT clients $(iot_count) (before $pre); $(print_lock)"
  event validated "{\"step\":\"AP04 ch11 with VDHIOT on 5 APs and VDHPRINT channel lock off\",\"iot_before\":$pre}"
}
out=$(run 2>&1); rc=$?
echo "$out"
case $rc in 0) v="gelukt: AP04 2.4 GHz op kanaal 11, VDHIOT op de andere vijf AP's (lock blijft), VDHPRINT zonder kanaal-lock, U1 terug op VDHPRINT";; 1) v="mislukt, automatisch teruggezet (VDHPRINT-lock aan, VDHIOT weer op alle AP's, AP04 kanaal 6)";; 2) v="niet uitgevoerd, voorwaarde niet gehaald, niets gewijzigd";; *) v="onverwachte exit $rc, controleer AP04 vanochtend";; esac
f="$HOME/mypka-handoff/$(date +%F)/$(date +%H%M%S)-atlas-to-larry-ap04-vdhiot.md"; mkdir -p "${f%/*}"
printf '# Atlas aan Larry: AP04 kanaal 11, stap B (chg-2026-11-04-001)\n\nUitslag %s: %s.\n\n```\n%s\n```\n\nTerugzetten: `hack/ops/chg-2026-11-04-001-ap04-vdhiot-night.sh rollback` en `hack/ops/chg-2026-11-02-003-ap04-ch11.sh rollback` (alleen 01:00-06:00).\n— Atlas (nachtrun, launchd)\n' "$(date '+%F %T %Z')" "$v" "$out" > "$f"
echo "$(date '+%F %T') rc=$rc $f" > "$STATE/done-$RUN_DATE"
exit "$rc"
