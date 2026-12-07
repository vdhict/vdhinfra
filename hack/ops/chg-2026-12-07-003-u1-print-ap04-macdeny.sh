#!/usr/bin/env bash
# chg-2026-12-07-003 (wq-196, tsk-2026-10-30-010): get the Snapmaker U1 back on VDHPRINT (PRINTER-VLAN, zone Printer).
# Window: 03:00-05:00 local only (after the console's own auto-update ~00:21-01:05Z). This script owns that window;
# the 2.4 GHz channel plan (wq-306) does not run in the same night.
#
# ROOT CAUSE (measured 07-12, UniFi system-log + stat/device + unifi-exporter history):
#   AP03 Slaapkamer's 2.4 GHz radio (wifi0) stopped on 2026-12-03 ~11:52Z and has been stuck in state INIT,
#   channel null, 0 clients ever since. There was no config, channel or provisioning event at that time.
#   VDHPRINT (2 GHz only) is broadcast only from AP03, so at 11:52:00Z the U1 left VDHPRINT/AP03 and joined its saved
#   VDHFEMFLEX on AP04 in the same second. AP03 is wired at 1G and has been up since 10-05, but has flapped
#   UNREACHABLE/RECONNECTED since 12-03.
#
# STEPS (each ends with a GET readback; no wlanconf/device object is printed or stored, reads stay in memory):
#   0  Repair AP03 2.4 GHz.
#        0a  cmd/devmgr force-provision AP03: no config change; wifi0 must reach RUN within 180 s.
#        0b  only if 0a did not fix it: integration API RESTART of AP03 (a full AP reboot, its 5 GHz clients move
#            to other APs); AP03 ONLINE + wifi0 RUN within 600 s.
#        Then the U1 gets up to 300 s to return by itself, with one kick-sta at 120 s.
#        Nothing to roll back: no config is written. If AP03 does not recover the run STOPS and is reported;
#        no A/B on top of a broken AP.
#   A  only if the U1 is still not on VDHPRINT after step 0, or FORCE_A=1: VDHPRINT also on AP04
#      (ap_group_ids [AP04-printer, AP03-printer], the S2 state of 13-11: fast apply, 0 household re-associations).
#      Channels are NOT touched: iot_channel_lock stays as it is (lifting it on 09-11 made the U1 unreachable).
#      Canary: AP04 broadcasts VDHPRINT, household counts back within 5 min. Else roll back A.
#   B  opt-in only (WITH_B=1): MAC deny of the U1 on VDHFEMFLEX + one kick-sta.
#      Trade-off: with B, a dead VDHPRINT radio leaves the printer OFFLINE instead of on the Internal zone, and
#      UnifiClientOffExpectedSsid (which fires only while connected) then stays silent.
#      Canary: household counts within 5 min, the U1 on VDHPRINT/172.16.7.10 with Fluidd 200 within 10 min.
#      Else roll back B and A to the exact before-state.
#
#   chg-2026-12-07-003-u1-print-ap04-macdeny.sh [--dry-run|run|rollback]
#   env: RUN_DATE=YYYYMMDD (local night), FORCE_A=1, WITH_B=1, CTRL_VERSION_OK, MIN_UP, TOL_TOTAL/TOL_AP/TOL_FEM
set -uo pipefail
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
CHG=chg-2026-12-07-003
OPSLOG=/Users/sheijden/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh
B=https://172.16.2.1/proxy/network
K=$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)
RUN_DATE=${RUN_DATE:-20261208}
CTRL_VERSION_OK=${CTRL_VERSION_OK:-11.1.61}   # Hermod changelog review 07-12 (reference_unifi_11_1_61)
MIN_UP=${MIN_UP:-1800}
FORCE_A=${FORCE_A:-0}; WITH_B=${WITH_B:-0}
TOL_TOTAL=${TOL_TOTAL:-3}; TOL_AP=${TOL_AP:-1}; TOL_FEM=${TOL_FEM:-2}   # natural night churn; U1 always excluded
STATE="$HOME/.local/state/atlas-$CHG"; mkdir -p "$STATE"

# Literal ids measured 2026-12-07 ~06:30-06:45Z (Network 11.1.61). Each is looked up live by name/MAC; on any
# mismatch the script STOPS before writing anything.
SITE_ID=88f7af54-98f8-306a-a1c7-c9349722b1f6
U1_MAC=40:d9:5a:7d:2e:06; U1_IP=172.16.7.10
AP03_NAME="AP03 - Slaapkamer"; AP03_MAC=80:2a:a8:d3:07:b4; AP03_IID=4f76f094-838b-3e77-b86b-6ccf44f4618e
AP04_NAME="AP04 - Zolder";     AP04_MAC=e0:63:da:39:3b:52; AP04_IID=a9260f65-4023-3fb4-bcc9-172c881c1e9a
WLAN_PRINT_NAME=VDHPRINT;      WLAN_PRINT_ID=e9ab0b26-4701-455c-9964-c5d45dbe8d30
WLAN_FEM_NAME=VDHFEMFLEX;      WLAN_FEM_ID=507a4a2f-eb55-4ac1-9e50-0e3e702670dc
GRP_AP03_NAME=AP03-printer;    GRP_AP03_ID=898ea480-2ced-4f73-96e1-cbcb526d07a5   # device_macs [AP03]
GRP_AP04_NAME=AP04-printer;    GRP_AP04_ID=878d9eb2-ca2d-46ea-8a8b-54d834eab166   # device_macs [AP04]

# get <path>: JSON body on stdout if HTTP 200 (kept in memory only, never written to disk), else return 1
get() { local out code; out=$(curl -sk --max-time 30 -w $'\n%{http_code}' -H "X-API-KEY: $K" "$B/$1") || return 1
  code=${out##*$'\n'}; [ "$code" = 200 ] || { echo "http $code ${1%%\?*}" > "$STATE/last-read"; return 1; }; printf '%s' "${out%$'\n'*}"; }
py() { python3 -I -c "$@"; }
event() { [ "$MODE" = --dry-run ] && return 0; "$OPSLOG" change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null 2>&1 || echo "(opslog event $1 not written)"; }
rc_of() { py 'import json,sys
try: m=json.load(sys.stdin)["meta"]; print(m.get("rc"), m.get("msg",""))
except Exception: print("error unparsed")'; }

ctrl() { get api/s/default/stat/sysinfo | py 'import json,sys;d=json.load(sys.stdin)["data"][0];print(d.get("version"),int(d.get("uptime") or 0))' 2>/dev/null || echo readfail 0; }
wlan_id() { get api/s/default/rest/wlanconf | py '
import json,sys
w=[x["_id"] for x in json.load(sys.stdin)["data"] if x.get("name")==sys.argv[1]]; print(w[0] if len(w)==1 else ("dup" if w else "none"))' "$1" 2>/dev/null || echo readfail; }
grp_id() { get v2/api/site/default/apgroups | py '
import json,sys
g=[x for x in json.load(sys.stdin) if x.get("name")==sys.argv[1]]
print("%s %s" % (g[0]["_id"], ",".join(g[0].get("device_macs",[]))) if len(g)==1 else ("dup" if g else "none"))' "$1" 2>/dev/null || echo readfail; }
idev() { get "integration/v1/sites/$SITE_ID/devices?limit=200" | py '
import json,sys
d=[x for x in json.load(sys.stdin)["data"] if x.get("name")==sys.argv[1]]
print("%s %s" % (d[0]["id"], d[0].get("macAddress")) if len(d)==1 else "none")' "$1" 2>/dev/null || echo readfail; }
# ap <mac>: "state=<1/0> up=<s> 2g=<radio state>/<ch>/<num_sta> vapPRINT=<up|absent> sta=<num clients>"
ap() { get api/s/default/stat/device | py '
import json,sys
for d in json.load(sys.stdin)["data"]:
  if d.get("mac")==sys.argv[1]:
    r=[x for x in d.get("radio_table_stats",[]) if x.get("radio")=="ng"]; r=r[0] if r else {}
    v=[x for x in d.get("vap_table",[]) if x.get("essid")=="VDHPRINT"]
    print("state=%s up=%s 2g=%s/%s/%s vapPRINT=%s" % (d.get("state"), d.get("uptime"), r.get("state"), r.get("channel"), r.get("num_sta"), "up" if v and v[0].get("up") else "absent")); break
else: print("none")' "$1" 2>/dev/null || echo readfail; }
radio_ok() { [[ "$1" == state=1\ * ]] && [[ "$1" == *" 2g=RUN/"* ]] && [[ "$1" != *" 2g=RUN/None/"* ]]; }
# wlan_state <id> <fields>: "<target fields JSON> <sha12 of all OTHER fields>" (no secret leaves python)
wlan_state() { get "api/s/default/rest/wlanconf/$1" | py '
import json,sys,hashlib
w=json.load(sys.stdin)["data"][0]; f=sys.argv[1].split(",")
print(json.dumps({k:w.get(k) for k in f},sort_keys=True,separators=(",",":")), hashlib.sha256(json.dumps({k:v for k,v in w.items() if k not in f},sort_keys=True).encode()).hexdigest()[:12])' "$2" 2>/dev/null || echo readfail; }
PRINT_F=ap_group_mode,ap_group_ids
FEM_F=mac_filter_enabled,mac_filter_list,mac_filter_policy
# counts: "<total> <on AP03> <on AP04> <on VDHFEMFLEX>" (household, U1 excluded; numbers only)
counts() { get api/s/default/stat/sta | py '
import json,sys
d=[c for c in json.load(sys.stdin)["data"] if c.get("mac")!=sys.argv[3]]
print(len(d), sum(c.get("ap_mac")==sys.argv[1] for c in d), sum(c.get("ap_mac")==sys.argv[2] for c in d), sum(c.get("essid")=="VDHFEMFLEX" for c in d))' "$AP03_MAC" "$AP04_MAC" "$U1_MAC" 2>/dev/null || echo readfail; }
u1() { # "<essid> <ip> <ap_mac>" | absent | readfail ; stat/sta/<mac> answers HTTP 400 UnknownStation when not associated
  local out code; out=$(curl -sk --max-time 20 -w $'\n%{http_code}' -H "X-API-KEY: $K" "$B/api/s/default/stat/sta/$U1_MAC") || { echo readfail; return; }
  code=${out##*$'\n'}; printf '%s' "${out%$'\n'*}" | py '
import json,sys
code=sys.argv[1]
try: d=json.load(sys.stdin)
except Exception: print("readfail"); sys.exit()
if code=="400" and (d.get("meta") or {}).get("msg")=="api.err.UnknownStation": print("absent")
elif code=="200" and d.get("data"): c=d["data"][0]; print(c.get("essid"), c.get("ip"), c.get("ap_mac"))
else: print("readfail")' "$code"; }
u1_print() { local p; p=$(u1); [ "${p%% *}" = VDHPRINT ] && [[ "$p" == *" $U1_IP "* ]] && [ "$(curl -s -o /dev/null --max-time 10 -w '%{http_code}' "http://$U1_IP/")" = 200 ]; }
kick_u1() { curl -sk --max-time 20 -X POST -H "X-API-KEY: $K" -H 'Content-Type: application/json' -d "{\"cmd\":\"kick-sta\",\"mac\":\"$U1_MAC\"}" "$B/api/s/default/cmd/stamgr" | rc_of; }
put_wlan() { curl -sk --max-time 20 -X PUT -H "X-API-KEY: $K" -H 'Content-Type: application/json' -d "$2" "$B/api/s/default/rest/wlanconf/$1" | rc_of; }
wait_u1() { # <seconds>: U1 on VDHPRINT/.7.10 with Fluidd 200; one kick-sta at 120 s if it sits on another SSID
  local i p kicked=0
  for i in $(seq 1 $(($1/15))); do sleep 15
    if u1_print; then echo "U1 on VDHPRINT after $((i*15)) s: $(u1)"; return 0; fi
    p=$(u1)
    if [ "$kicked" = 0 ] && [ $((i*15)) -ge 120 ] && [ "$p" != absent ] && [ "$p" != readfail ] && [ "${p%% *}" != VDHPRINT ]; then
      echo "U1 on ${p%% *} after $((i*15)) s: kick-sta $(kick_u1)"; kicked=1; fi
  done
  echo "U1 NOT on VDHPRINT after $1 s: $(u1)"; return 1; }
# canary <label> <check-ap03 0|1>: household back within 5 min (AP03 only after a restart moved its clients away)
canary() {
  local i c t a3 a4 f
  for i in $(seq 1 10); do sleep 30; c=$(counts); [ "$c" = readfail ] && continue
    read -r t a3 a4 f <<<"$c"
    if [ "$t" -ge $((T0-TOL_TOTAL)) ] && [ "$a4" -ge $((A40-TOL_AP)) ] && [ "$f" -ge $((F0-TOL_FEM)) ]; then
      echo "canary $1 ok after $((i*30)) s: total $t/$T0 ap03 $a3/$A30 ap04 $a4/$A40 vdhfemflex $f/$F0"; return 0; fi
  done
  echo "canary $1 FAILED after 300 s: total ${t:-?}/$T0 ap03 ${a3:-?}/$A30 ap04 ${a4:-?}/$A40 vdhfemflex ${f:-?}/$F0"; return 1; }

PRINT_BEFORE_BODY="{\"ap_group_mode\":\"groups\",\"ap_group_ids\":[\"$GRP_AP03_ID\"]}"
PRINT_A_BODY="{\"ap_group_mode\":\"groups\",\"ap_group_ids\":[\"$GRP_AP04_ID\",\"$GRP_AP03_ID\"]}"
PRINT_BEFORE_STATE="{\"ap_group_ids\":[\"$GRP_AP03_ID\"],\"ap_group_mode\":\"groups\"}"
PRINT_A_STATE="{\"ap_group_ids\":[\"$GRP_AP04_ID\",\"$GRP_AP03_ID\"],\"ap_group_mode\":\"groups\"}"
FEM_BEFORE_BODY='{"mac_filter_enabled":false,"mac_filter_policy":"allow","mac_filter_list":[]}'
FEM_B_BODY="{\"mac_filter_enabled\":true,\"mac_filter_policy\":\"deny\",\"mac_filter_list\":[\"$U1_MAC\"]}"
FEM_BEFORE_STATE='{"mac_filter_enabled":false,"mac_filter_list":[],"mac_filter_policy":"allow"}'
FEM_B_STATE="{\"mac_filter_enabled\":true,\"mac_filter_list\":[\"$U1_MAC\"],\"mac_filter_policy\":\"deny\"}"
rollback_a() { echo "rollback A: PUT VDHPRINT $PRINT_BEFORE_BODY -> $(put_wlan "$WLAN_PRINT_ID" "$PRINT_BEFORE_BODY")"; sleep 5
  local s; s=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); echo "rollback A readback: $s (other-field hash before ${PH0:-?})"; [ "${s%% *}" = "$PRINT_BEFORE_STATE" ]; }
rollback_b() { echo "rollback B: PUT VDHFEMFLEX $FEM_BEFORE_BODY -> $(put_wlan "$WLAN_FEM_ID" "$FEM_BEFORE_BODY")"; sleep 5
  local s; s=$(wlan_state "$WLAN_FEM_ID" "$FEM_F"); echo "rollback B readback: $s (other-field hash before ${FH0:-?})"; [ "${s%% *}" = "$FEM_BEFORE_STATE" ]; }

MODE=${1:---dry-run}
case "$MODE" in --dry-run|run|rollback) ;; *) echo "usage: $0 [--dry-run|run|rollback]" >&2; exit 64 ;; esac
echo "$CHG $MODE start $(date -u +%FT%TZ) (local $(date +%H:%M)) FORCE_A=$FORCE_A WITH_B=$WITH_B"

# ── lookups: every literal must equal its live lookup, else stop (nothing changed) ──
read -r VER UP < <(ctrl)
[ "$VER" = readfail ] && { echo "stop: controller read failed ($(cat "$STATE/last-read" 2>/dev/null)); nothing changed"; exit 2; }
chk() { if [ "$2" = "$3" ]; then echo "id ok: $1 = $2"; else echo "stop: $1 live '$2' != literal '$3'; nothing changed"; exit 2; fi; }
chk "wlan $WLAN_PRINT_NAME" "$(wlan_id "$WLAN_PRINT_NAME")" "$WLAN_PRINT_ID"
chk "wlan $WLAN_FEM_NAME" "$(wlan_id "$WLAN_FEM_NAME")" "$WLAN_FEM_ID"
chk "apgroup $GRP_AP03_NAME" "$(grp_id "$GRP_AP03_NAME")" "$GRP_AP03_ID $AP03_MAC"
chk "apgroup $GRP_AP04_NAME" "$(grp_id "$GRP_AP04_NAME")" "$GRP_AP04_ID $AP04_MAC"
chk "device $AP03_NAME" "$(idev "$AP03_NAME")" "$AP03_IID $AP03_MAC"
chk "device $AP04_NAME" "$(idev "$AP04_NAME")" "$AP04_IID $AP04_MAC"

PS0=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); FS0=$(wlan_state "$WLAN_FEM_ID" "$FEM_F")
{ [ "$PS0" = readfail ] || [ "$FS0" = readfail ]; } && { echo "stop: wlan state read failed; nothing changed"; exit 2; }
PH0=${PS0##* }; FH0=${FS0##* }
C0=$(counts); [ "$C0" = readfail ] && { echo "stop: client counts read failed; nothing changed"; exit 2; }
read -r T0 A30 A40 F0 <<<"$C0"
U0=$(u1); AP03_0=$(ap "$AP03_MAC"); AP04_0=$(ap "$AP04_MAC")
echo "before: controller $VER up ${UP}s | VDHPRINT $PS0 | VDHFEMFLEX $FS0"
echo "before: household total $T0, AP03 $A30, AP04 $A40, VDHFEMFLEX $F0 (U1 excluded) | U1 $U0"
echo "before: AP03 $AP03_0 | AP04 $AP04_0"
printf '%s\n' "$(date -u +%FT%TZ) $PS0 | $FS0 | $C0 | $U0 | AP03 $AP03_0 | AP04 $AP04_0" >> "$STATE/before.log"

if [ "$MODE" = rollback ]; then
  echo "manual rollback of A/B to the 07-12 before-state (step 0 writes no config, nothing to roll back)"
  if [ "${FS0%% *}" = "$FEM_BEFORE_STATE" ]; then echo "VDHFEMFLEX already at before-state"; else rollback_b || echo "rollback B readback WRONG"; fi
  if [ "${PS0%% *}" = "$PRINT_BEFORE_STATE" ]; then echo "VDHPRINT already at before-state"; else rollback_a || echo "rollback A readback WRONG"; fi
  event rolled_back '{"step":"manual rollback: VDHFEMFLEX mac filter off, VDHPRINT AP03-printer only"}'; exit 0
fi

fail=0
[ "$VER" = "$CTRL_VERSION_OK" ] || { echo "precondition: controller $VER not reviewed (expected $CTRL_VERSION_OK)"; fail=1; }
[ "$UP" -ge "$MIN_UP" ] || { echo "precondition: controller up only ${UP}s (< ${MIN_UP}s)"; fail=1; }
[ "${PS0%% *}" = "$PRINT_BEFORE_STATE" ] || { echo "precondition: VDHPRINT groups not at the expected before-state"; fail=1; }
[ "${FS0%% *}" = "$FEM_BEFORE_STATE" ] || { echo "precondition: VDHFEMFLEX mac filter not at the expected before-state"; fail=1; }
[ "$U0" != absent ] && [ "$U0" != readfail ] || { echo "precondition: U1 not associated ($U0): its return cannot be proven"; fail=1; }
[ "$T0" -ge 5 ] || { echo "precondition: household total $T0 < 5, canary meaningless"; fail=1; }
[[ "$AP04_0" == state=1\ * ]] || { echo "precondition: AP04 not connected ($AP04_0)"; fail=1; }
if radio_ok "$AP03_0"; then NEED0=0; echo "note: AP03 2.4 GHz already RUN, step 0 skipped"; else NEED0=1; fi

if [ "$MODE" = --dry-run ]; then
  echo "dry run (no writes). Would:"
  [ "$NEED0" = 1 ] && echo "  0a: POST cmd/devmgr {cmd:force-provision, mac:$AP03_MAC}; wait 180 s for AP03 2g=RUN" \
                   && echo "  0b: if not RUN: POST integration/v1/sites/$SITE_ID/devices/$AP03_IID/actions {action:RESTART}; wait 600 s for AP03 state=1 + 2g=RUN; household canary 5 min" \
                   && echo "      then U1 300 s to return (one kick-sta at 120 s); AP03 not recovered = STOP, report"
  echo "  A (only if U1 still not on VDHPRINT, or FORCE_A=1): PUT rest/wlanconf/$WLAN_PRINT_ID $PRINT_A_BODY; readback $PRINT_A_STATE + other-field hash $PH0; AP04 vapPRINT up; canary 5 min; rollback $PRINT_BEFORE_BODY"
  echo "  B (only with WITH_B=1): PUT rest/wlanconf/$WLAN_FEM_ID $FEM_B_BODY; readback $FEM_B_STATE + other-field hash $FH0; kick-sta; canary; U1 VDHPRINT $U1_IP Fluidd 200 in 600 s; rollback $FEM_BEFORE_BODY then A"
  echo "  run gate: local date $RUN_DATE, 03:00-05:00 (now $(date +%Y%m%d) $(date +%H:%M))"
  if [ "$fail" = 0 ]; then echo "dry run: preconditions OK"; else echo "dry run: preconditions NOT met (a run would stop here, nothing changed)"; fi
  exit 0
fi

[ -e "$STATE/done-$RUN_DATE" ] && { echo "already done: $(cat "$STATE/done-$RUN_DATE")"; exit 0; }
[ "$(date +%Y%m%d)" = "$RUN_DATE" ] || { echo "only the night of $RUN_DATE; not running"; exit 0; }
h=$((10#$(date +%H))); { [ "$h" -ge 3 ] && [ "$h" -lt 5 ]; } || { echo "refused: outside 03:00-05:00 local" >&2; exit 75; }
[ "$fail" = 0 ] || { echo "stop: preconditions not met; nothing changed"; event executed '{"step":"night run stopped on preconditions, nothing changed"}'; exit 2; }

# ── step 0: repair AP03 2.4 GHz (no config write) ──
if [ "$NEED0" = 1 ]; then
  r=$(curl -sk --max-time 20 -X POST -H "X-API-KEY: $K" -H 'Content-Type: application/json' -d "{\"cmd\":\"force-provision\",\"mac\":\"$AP03_MAC\"}" "$B/api/s/default/cmd/devmgr" | rc_of)
  echo "0a force-provision AP03: $r"; s=""
  for _ in $(seq 1 18); do sleep 10; s=$(ap "$AP03_MAC"); radio_ok "$s" && break; done
  echo "0a readback AP03: $s"
  if radio_ok "$s"; then event executed "{\"step\":\"0a force-provision AP03\",\"rc\":\"$r\",\"ap03\":\"$s\"}"
  else
    r=$(curl -sk --max-time 20 -X POST -H "X-API-KEY: $K" -H 'Content-Type: application/json' -d '{"action":"RESTART"}' -w ' http=%{http_code}' "$B/integration/v1/sites/$SITE_ID/devices/$AP03_IID/actions" | tail -c 20)
    echo "0b RESTART AP03: $r"
    for _ in $(seq 1 60); do sleep 10; s=$(ap "$AP03_MAC"); radio_ok "$s" && break; done
    echo "0b readback AP03: $s"
    if ! radio_ok "$s"; then
      event executed "{\"step\":\"0b RESTART AP03 did not restore 2.4 GHz, run stopped\",\"ap03\":\"$s\"}"
      echo "STOP: AP03 2.4 GHz not recovered after force-provision + restart; hardware/firmware issue, no A/B on top"; exit 1; fi
    event executed "{\"step\":\"0b RESTART AP03\",\"ap03\":\"$s\"}"
    canary step0 || echo "WARN: household canary after AP03 restart not met (no config to roll back)"
  fi
  wait_u1 300 && U1OK=1 || U1OK=0
else U1OK=0; u1_print && U1OK=1; fi
event executed "{\"step\":\"after step 0\",\"u1\":\"$(u1)\",\"u1_on_vdhprint\":$U1OK}"

# ── step A (conditional) ──
if [ "$U1OK" = 0 ] || [ "$FORCE_A" = 1 ]; then
  echo "A: PUT VDHPRINT -> $(put_wlan "$WLAN_PRINT_ID" "$PRINT_A_BODY")"; sleep 5
  PS1=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); echo "A readback: $PS1 (other-field hash before $PH0)"
  if [ "${PS1%% *}" != "$PRINT_A_STATE" ] || [ "${PS1##* }" != "$PH0" ]; then
    echo "A readback wrong"; rollback_a; event rolled_back '{"step":"A readback wrong, VDHPRINT back to AP03-printer"}'; exit 1; fi
  v=""; for _ in $(seq 1 12); do sleep 10; v=$(ap "$AP04_MAC"); [[ "$v" == *vapPRINT=up* ]] && break; done
  echo "A: AP04 $v (before $AP04_0)"
  if [[ "$v" != *vapPRINT=up* ]] || ! canary A; then
    rollback_a; canary rollback-A || true; event rolled_back "{\"step\":\"A canary failed, VDHPRINT back to AP03-printer\",\"ap04\":\"$v\"}"; exit 1; fi
  event executed "{\"step\":\"A: VDHPRINT on AP04-printer+AP03-printer\",\"ap04\":\"$v\"}"
  if [ "$U1OK" = 0 ]; then wait_u1 300 && U1OK=1; fi
fi

# ── step B (opt-in) ──
if [ "$WITH_B" = 1 ]; then
  echo "B: PUT VDHFEMFLEX -> $(put_wlan "$WLAN_FEM_ID" "$FEM_B_BODY")"; sleep 5
  FS1=$(wlan_state "$WLAN_FEM_ID" "$FEM_F"); echo "B readback: $FS1 (other-field hash before $FH0)"
  if [ "${FS1%% *}" != "$FEM_B_STATE" ] || [ "${FS1##* }" != "$FH0" ]; then
    echo "B readback wrong"; rollback_b; [ "${PS1:-}" ] && rollback_a; event rolled_back '{"step":"B readback wrong, back to before-state"}'; exit 1; fi
  p=$(u1); [ "${p%% *}" = VDHFEMFLEX ] && echo "B: U1 still on VDHFEMFLEX, kick-sta $(kick_u1)"
  if ! canary B || ! wait_u1 600; then
    rollback_b; [ "${PS1:-}" ] && rollback_a; canary rollback-B || true
    event rolled_back '{"step":"B canary or U1 return failed, back to before-state"}'; exit 1; fi
  U1OK=1; event executed '{"step":"B: VDHFEMFLEX mac deny U1"}'
fi

nc -z -G 3 -w 3 172.16.2.1 443 >/dev/null 2>&1 && c=open || c=closed
nc -z -G 3 -w 3 "$U1_IP" 7125 >/dev/null 2>&1 && m=open || m=closed
echo "after: U1 $(u1) | moonraker 7125 $m (control 172.16.2.1:443 $c) | AP03 $(ap "$AP03_MAC") | AP04 $(ap "$AP04_MAC") | household $(counts)"
echo "after: VDHPRINT $(wlan_state "$WLAN_PRINT_ID" "$PRINT_F") | VDHFEMFLEX $(wlan_state "$WLAN_FEM_ID" "$FEM_F")"
date -u +%FT%TZ > "$STATE/done-$RUN_DATE"
if [ "$U1OK" = 1 ]; then event validated "{\"step\":\"done\",\"u1\":\"VDHPRINT $U1_IP\",\"moonraker_7125\":\"$m\",\"control\":\"$c\",\"next\":\"UnifiClientOffExpectedSsid must resolve\"}"; exit 0
else event validated '{"step":"done, U1 NOT on VDHPRINT (report; household step: forget VDHFEMFLEX on the printer)"}'; exit 1; fi
