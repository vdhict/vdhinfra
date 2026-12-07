#!/usr/bin/env bash
# chg-2026-12-07-003 (wq-196, tsk-2026-10-30-010): get the Snapmaker U1 back on VDHPRINT (PRINTER-VLAN, zone Printer)
# and keep it there. Window: 03:00-05:00 local only (after the console's own auto-update, which lands ~00:21-01:05Z).
#
# Why: on 06-12 13:37Z the U1 fell back to its saved SSID VDHFEMFLEX (CLIENT-VLAN = Internal zone, so the Printer
# segmentation is bypassed and port 1884 is open to all of Internal). A kick-sta on 07-12 06:07Z sent it straight back
# to VDHFEMFLEX through AP04 Zolder (-57 dBm). VDHPRINT is broadcast only from AP03 Slaapkamer since the 13-11
# wifi-move (chg-2026-10-30-004 S3). That move only got VDHPRINT's iot_channel_lock off AP04 for the ch-11 project;
# AP04 was never unsuitable. A MAC deny alone could leave the printer offline, so:
#   Step A  VDHPRINT on AP04 + AP03: PUT rest/wlanconf/<VDHPRINT> {ap_group_mode:groups, ap_group_ids:[AP04-printer,
#           AP03-printer]}. This is exactly the S2 state of 13-11: fast apply, 0 household re-associations.
#           Canary: AP04 broadcasts VDHPRINT, and the AP04 household clients + the house total are back within 5 min.
#           Else roll back A.
#   Step B  MAC deny on VDHFEMFLEX: PUT rest/wlanconf/<VDHFEMFLEX> {mac_filter_enabled:true, mac_filter_policy:deny,
#           mac_filter_list:[U1]}, then one kick-sta.
#           Canary: VDHFEMFLEX household clients back within 5 min, and the U1 on VDHPRINT with 172.16.7.10 and
#           Fluidd 200 within 10 min. Else roll back B, then A, to the exact before-state.
# Every write gets a GET readback of the target fields plus a hash of all OTHER fields (passphrases are never printed
# or stored). Household counts are numbers only, never names.
# Note: with step A, VDHPRINT's iot_channel_lock applies to AP04 again. That is harmless today (VDHIOT on All APs
# locks AP04's 2.4 GHz anyway, and every AP is on ch 6), but it is one more lock for any later AP04 channel change.
#
#   chg-2026-12-07-003-u1-print-ap04-macdeny.sh [--dry-run|run|rollback]
#   env: RUN_DATE=YYYYMMDD (night the run may execute, local date), CTRL_VERSION_OK, MIN_UP, OPSLOG_NOPUSH=1 (opslog)
set -uo pipefail
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
CHG=chg-2026-12-07-003
OPSLOG=/Users/sheijden/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh
B=https://172.16.2.1/proxy/network
K=$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)
RUN_DATE=${RUN_DATE:-20261208}
CTRL_VERSION_OK=${CTRL_VERSION_OK:-11.1.61}   # Hermod changelog review 07-12 (reference_unifi_11_1_61)
MIN_UP=${MIN_UP:-1800}
# canary tolerances (natural night churn): house total, AP04 household, VDHFEMFLEX household (U1 always excluded)
TOL_TOTAL=${TOL_TOTAL:-3}; TOL_AP04=${TOL_AP04:-1}; TOL_FEM=${TOL_FEM:-2}
STATE="$HOME/.local/state/atlas-$CHG"; mkdir -p "$STATE"

# Literal ids measured 2026-12-07 ~06:30Z (Network 11.1.61). The script looks each one up live by name/MAC and STOPS
# if the live value differs, so it never acts on a stale id.
U1_MAC=40:d9:5a:7d:2e:06
U1_IP=172.16.7.10
AP04_NAME="AP04 - Zolder";       AP04_MAC=e0:63:da:39:3b:52
WLAN_PRINT_NAME=VDHPRINT;        WLAN_PRINT_ID=e9ab0b26-4701-455c-9964-c5d45dbe8d30
WLAN_FEM_NAME=VDHFEMFLEX;        WLAN_FEM_ID=507a4a2f-eb55-4ac1-9e50-0e3e702670dc
GRP_AP03_NAME=AP03-printer;      GRP_AP03_ID=898ea480-2ced-4f73-96e1-cbcb526d07a5   # device_macs [80:2a:a8:d3:07:b4]
GRP_AP04_NAME=AP04-printer;      GRP_AP04_ID=878d9eb2-ca2d-46ea-8a8b-54d834eab166   # device_macs [e0:63:da:39:3b:52]

api() { curl -sk --max-time 20 -H "X-API-KEY: $K" -H 'Content-Type: application/json' "$@"; }
jget() { # <path>: body on stdout if HTTP 200 and JSON with "data" (or a list); else note "<http>" and exit 1
  local code; code=$(curl -sk --max-time 30 -o "$STATE/body" -w '%{http_code}' -H "X-API-KEY: $K" "$B/$1") || code="curl-$?"
  if [ "$code" = 200 ] && python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));sys.exit(0 if isinstance(d,list) or "data" in d else 1)' "$STATE/body" 2>/dev/null
  then cat "$STATE/body"; : > "$STATE/body"; else echo "http $code, ${1%%\?*}" > "$STATE/last-read"; : > "$STATE/body"; return 1; fi; }
readfail() { echo "read failed ($(cat "$STATE/last-read" 2>/dev/null || echo unknown))"; }
event() { [ "$MODE" = --dry-run ] && return 0; "$OPSLOG" change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null 2>&1 || echo "(opslog event $1 not written)"; }
rc_of() { python3 -I -c 'import json,sys
try: m=json.load(sys.stdin)["meta"]; print(m.get("rc"), m.get("msg",""))
except Exception: print("error unparsed")'; }

ctrl() { jget api/s/default/stat/sysinfo | python3 -I -c 'import json,sys;d=json.load(sys.stdin)["data"][0];print(d.get("version"),int(d.get("uptime") or 0))' 2>/dev/null || echo readfail 0; }
wlan_id() { jget api/s/default/rest/wlanconf | python3 -I -c '
import json,sys
w=[x["_id"] for x in json.load(sys.stdin)["data"] if x.get("name")==sys.argv[1]]; print(w[0] if len(w)==1 else ("dup" if w else "none"))' "$1" 2>/dev/null || echo readfail; }
grp_id() { jget v2/api/site/default/apgroups | python3 -I -c '
import json,sys
g=[x for x in json.load(sys.stdin) if x.get("name")==sys.argv[1]]
print("%s %s" % (g[0]["_id"], ",".join(g[0].get("device_macs",[]))) if len(g)==1 else ("dup" if g else "none"))' "$1" 2>/dev/null || echo readfail; }
ap_mac() { jget api/s/default/stat/device | python3 -I -c '
import json,sys
d=[x.get("mac") for x in json.load(sys.stdin)["data"] if x.get("name")==sys.argv[1]]; print(d[0] if len(d)==1 else "none")' "$1" 2>/dev/null || echo readfail; }
# wlan_state <id> <fields,comma>: "<field values as JSON> <sha12 of all other fields>" (no secret leaves python)
wlan_state() { jget "api/s/default/rest/wlanconf/$1" | python3 -I -c '
import json,sys,hashlib
w=json.load(sys.stdin)["data"][0]; f=sys.argv[1].split(",")
other={k:v for k,v in w.items() if k not in f}
print(json.dumps({k:w.get(k) for k in f},sort_keys=True,separators=(",",":")), hashlib.sha256(json.dumps(other,sort_keys=True).encode()).hexdigest()[:12])' "$2" 2>/dev/null || echo readfail; }
PRINT_F=ap_group_mode,ap_group_ids
FEM_F=mac_filter_enabled,mac_filter_list,mac_filter_policy
# counts: "<total> <on AP04 excl U1> <on VDHFEMFLEX excl U1>"
counts() { jget api/s/default/stat/sta | python3 -I -c '
import json,sys
d=[c for c in json.load(sys.stdin)["data"] if c.get("mac")!=sys.argv[2]]
print(len(d), sum(c.get("ap_mac")==sys.argv[1] for c in d), sum(c.get("essid")=="VDHFEMFLEX" for c in d))' "$AP04_MAC" "$U1_MAC" 2>/dev/null || echo readfail; }
ap04_print_vap() { jget api/s/default/stat/device | python3 -I -c '
import json,sys
for d in json.load(sys.stdin)["data"]:
  if d.get("mac")==sys.argv[1]:
    v=[x for x in d.get("vap_table",[]) if x.get("essid")=="VDHPRINT"]
    ng=[r.get("channel") for r in d.get("radio_table",[]) if r.get("radio")=="ng"]
    print("vap=%s ch=%s" % ("up" if v and v[0].get("up") else "absent", ng[0] if ng else "?"))' "$AP04_MAC" 2>/dev/null || echo readfail; }
u1() { # "<essid> <ip> <ap_mac>" | absent | readfail ; stat/sta/<mac> answers HTTP 400 UnknownStation when not associated
  local code; code=$(curl -sk --max-time 20 -o "$STATE/u1" -w '%{http_code}' -H "X-API-KEY: $K" "$B/api/s/default/stat/sta/$U1_MAC") || code=000
  python3 -I -c '
import json,sys
code=sys.argv[2]
try: d=json.load(open(sys.argv[1]))
except Exception: print("readfail"); sys.exit()
if code=="400" and (d.get("meta") or {}).get("msg")=="api.err.UnknownStation": print("absent")
elif code=="200" and d.get("data"): c=d["data"][0]; print(c.get("essid"), c.get("ip"), c.get("ap_mac"))
else: print("readfail")' "$STATE/u1" "$code"; : > "$STATE/u1"; }
u1_http() { curl -s -o /dev/null --max-time 10 -w '%{http_code}' "http://$U1_IP/" || true; }
kick_u1() { api -X POST -d "{\"cmd\":\"kick-sta\",\"mac\":\"$U1_MAC\"}" "$B/api/s/default/cmd/stamgr" | rc_of; }
put_wlan() { api -X PUT -d "$2" "$B/api/s/default/rest/wlanconf/$1" | rc_of; }   # legacy rest PUT merges the given fields

PRINT_BEFORE_BODY="{\"ap_group_mode\":\"groups\",\"ap_group_ids\":[\"$GRP_AP03_ID\"]}"
PRINT_A_BODY="{\"ap_group_mode\":\"groups\",\"ap_group_ids\":[\"$GRP_AP04_ID\",\"$GRP_AP03_ID\"]}"
PRINT_BEFORE_STATE="{\"ap_group_ids\":[\"$GRP_AP03_ID\"],\"ap_group_mode\":\"groups\"}"
PRINT_A_STATE="{\"ap_group_ids\":[\"$GRP_AP04_ID\",\"$GRP_AP03_ID\"],\"ap_group_mode\":\"groups\"}"
FEM_BEFORE_BODY='{"mac_filter_enabled":false,"mac_filter_policy":"allow","mac_filter_list":[]}'
FEM_B_BODY="{\"mac_filter_enabled\":true,\"mac_filter_policy\":\"deny\",\"mac_filter_list\":[\"$U1_MAC\"]}"
FEM_BEFORE_STATE='{"mac_filter_enabled":false,"mac_filter_list":[],"mac_filter_policy":"allow"}'
FEM_B_STATE="{\"mac_filter_enabled\":true,\"mac_filter_list\":[\"$U1_MAC\"],\"mac_filter_policy\":\"deny\"}"

rollback_a() {
  echo "rollback A: PUT VDHPRINT $PRINT_BEFORE_BODY -> $(put_wlan "$WLAN_PRINT_ID" "$PRINT_BEFORE_BODY")"; sleep 5
  local s; s=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); echo "rollback A readback: $s (hash before ${PH0:-?})"
  [ "${s%% *}" = "$PRINT_BEFORE_STATE" ]; }
rollback_b() {
  echo "rollback B: PUT VDHFEMFLEX $FEM_BEFORE_BODY -> $(put_wlan "$WLAN_FEM_ID" "$FEM_BEFORE_BODY")"; sleep 5
  local s; s=$(wlan_state "$WLAN_FEM_ID" "$FEM_F"); echo "rollback B readback: $s (hash before ${FH0:-?})"
  [ "${s%% *}" = "$FEM_BEFORE_STATE" ]; }
# canary_house <label>: household numbers back within 5 min (TOL_* allow natural churn at night)
canary_house() {
  local i c t a f
  for i in $(seq 1 10); do sleep 30; c=$(counts); [ "$c" = readfail ] && continue
    read -r t a f <<<"$c"
    if [ "$t" -ge $((T0-TOL_TOTAL)) ] && [ "$a" -ge $((A0-TOL_AP04)) ] && [ "$f" -ge $((F0-TOL_FEM)) ]; then echo "canary $1 ok after $((i*30)) s: total $t/$T0 ap04 $a/$A0 vdhfemflex $f/$F0"; return 0; fi
  done
  echo "canary $1 FAILED after 300 s: total ${t:-?}/$T0 ap04 ${a:-?}/$A0 vdhfemflex ${f:-?}/$F0"; return 1; }
wait_u1_print() { # up to 600 s: U1 on VDHPRINT with the reserved IP and Fluidd 200; one kick-sta at 120 s if on another SSID
  local i p kicked=0
  for i in $(seq 1 40); do sleep 15; p=$(u1)
    if [ "$p" != absent ] && [ "$p" != readfail ] && [ "${p%% *}" = VDHPRINT ] && [[ "$p" == *" $U1_IP "* ]] && [ "$(u1_http)" = 200 ]; then
      echo "U1 ok after $((i*15)) s: $p"; return 0; fi
    if [ "$kicked" = 0 ] && [ $((i*15)) -ge 120 ] && [ "$p" != absent ] && [ "$p" != readfail ] && [ "${p%% *}" != VDHPRINT ]; then
      echo "U1 on ${p%% *} after $((i*15)) s: kick-sta $(kick_u1)"; kicked=1; fi
  done
  echo "U1 NOT on VDHPRINT after 600 s: $p, fluidd $(u1_http)"; return 1; }

MODE=${1:---dry-run}
case "$MODE" in --dry-run|run|rollback) ;; *) echo "usage: $0 [--dry-run|run|rollback]" >&2; exit 64 ;; esac
echo "$CHG $MODE start $(date -u +%FT%TZ) (local $(date +%H:%M))"

# ── lookups: every literal id must match its live lookup, else stop (nothing changed) ──
read -r VER UP < <(ctrl)
[ "$VER" = readfail ] && { echo "stop: controller $(readfail); nothing changed"; exit 2; }
chk() { # <label> <live> <expected>
  if [ "$2" = "$3" ]; then echo "id ok: $1 = $2"; else echo "stop: $1 live '$2' != literal '$3'; nothing changed"; exit 2; fi; }
chk "wlan $WLAN_PRINT_NAME" "$(wlan_id "$WLAN_PRINT_NAME")" "$WLAN_PRINT_ID"
chk "wlan $WLAN_FEM_NAME" "$(wlan_id "$WLAN_FEM_NAME")" "$WLAN_FEM_ID"
chk "apgroup $GRP_AP03_NAME" "$(grp_id "$GRP_AP03_NAME")" "$GRP_AP03_ID 80:2a:a8:d3:07:b4"
chk "apgroup $GRP_AP04_NAME" "$(grp_id "$GRP_AP04_NAME")" "$GRP_AP04_ID $AP04_MAC"
chk "device $AP04_NAME" "$(ap_mac "$AP04_NAME")" "$AP04_MAC"

PS0=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); FS0=$(wlan_state "$WLAN_FEM_ID" "$FEM_F")
[ "$PS0" = readfail ] || [ "$FS0" = readfail ] && { echo "stop: wlan state $(readfail); nothing changed"; exit 2; }
PH0=${PS0##* }; FH0=${FS0##* }
C0=$(counts); [ "$C0" = readfail ] && { echo "stop: client counts $(readfail); nothing changed"; exit 2; }
read -r T0 A0 F0 <<<"$C0"
U0=$(u1); V0=$(ap04_print_vap)
echo "before: controller $VER up ${UP}s | VDHPRINT $PS0 | VDHFEMFLEX $FS0 | clients total $T0, on AP04 $A0, on VDHFEMFLEX $F0 (U1 excluded) | U1 $U0 | AP04 VDHPRINT $V0"
printf '%s\n' "$(date -u +%FT%TZ) $PS0 | $FS0 | $C0 | $U0 | $V0" >> "$STATE/before.log"

if [ "$MODE" = rollback ]; then
  echo "manual rollback to the before-state of 07-12"
  [ "${FS0%% *}" = "$FEM_BEFORE_STATE" ] && echo "VDHFEMFLEX already at before-state" || rollback_b || echo "rollback B readback WRONG"
  [ "${PS0%% *}" = "$PRINT_BEFORE_STATE" ] && echo "VDHPRINT already at before-state" || rollback_a || echo "rollback A readback WRONG"
  event rolled_back '{"step":"manual rollback: VDHFEMFLEX mac filter off, VDHPRINT AP03-printer only"}'; exit 0
fi

# ── preconditions (also evaluated in dry-run) ──
fail=0
[ "$VER" = "$CTRL_VERSION_OK" ] || { echo "precondition: controller $VER not reviewed (expected $CTRL_VERSION_OK)"; fail=1; }
[ "$UP" -ge "$MIN_UP" ] || { echo "precondition: controller up only ${UP}s (< ${MIN_UP}s, restart or upgrade)"; fail=1; }
[ "${PS0%% *}" = "$PRINT_BEFORE_STATE" ] || { echo "precondition: VDHPRINT groups not at expected before-state"; fail=1; }
[ "${FS0%% *}" = "$FEM_BEFORE_STATE" ] || { echo "precondition: VDHFEMFLEX mac filter not at expected before-state"; fail=1; }
[ "$U0" != absent ] && [ "$U0" != readfail ] || { echo "precondition: U1 not associated ($U0): its return cannot be proven"; fail=1; }
[ "${U0%% *}" = VDHPRINT ] && echo "note: U1 already on VDHPRINT; steps A+B still prevent the next fallback"
[ "$T0" -ge 5 ] || { echo "precondition: house total $T0 < 5, canary meaningless"; fail=1; }

if [ "$MODE" = --dry-run ]; then
  echo "dry run (no writes). Would:"
  echo "  A: PUT rest/wlanconf/$WLAN_PRINT_ID $PRINT_A_BODY ; expect readback $PRINT_A_STATE, other-field hash $PH0; AP04 VDHPRINT vap up; canary 5 min"
  echo "  B: PUT rest/wlanconf/$WLAN_FEM_ID $FEM_B_BODY ; expect readback $FEM_B_STATE, other-field hash $FH0; kick-sta $U1_MAC; canary 5 min; U1 VDHPRINT $U1_IP Fluidd 200 within 600 s"
  echo "  rollback B: $FEM_BEFORE_BODY ; rollback A: $PRINT_BEFORE_BODY"
  echo "  run gate: local date $RUN_DATE, 03:00-05:00 (now $(date +%Y%m%d) $(date +%H:%M))"
  [ "$fail" = 0 ] && echo "dry run: preconditions OK" || echo "dry run: preconditions NOT met (a run would stop here, nothing changed)"
  exit 0
fi

# ── run gates ──
[ -e "$STATE/done-$RUN_DATE" ] && { echo "already done: $(cat "$STATE/done-$RUN_DATE")"; exit 0; }
[ "$(date +%Y%m%d)" = "$RUN_DATE" ] || { echo "only the night of $RUN_DATE; not running"; exit 0; }
h=$((10#$(date +%H))); [ "$h" -ge 3 ] && [ "$h" -lt 5 ] || { echo "refused: outside 03:00-05:00 local" >&2; exit 75; }
[ "$fail" = 0 ] || { echo "stop: preconditions not met; nothing changed"; event executed '{"step":"night run stopped on preconditions, nothing changed"}'; exit 2; }

# ── step A ──
echo "A: PUT VDHPRINT -> $(put_wlan "$WLAN_PRINT_ID" "$PRINT_A_BODY")"; sleep 5
PS1=$(wlan_state "$WLAN_PRINT_ID" "$PRINT_F"); echo "A readback: $PS1 (other-field hash before $PH0)"
if [ "${PS1%% *}" != "$PRINT_A_STATE" ] || [ "${PS1##* }" != "$PH0" ]; then
  echo "A readback wrong"; rollback_a; event rolled_back '{"step":"A readback wrong, VDHPRINT back to AP03-printer"}'; exit 1; fi
v=absent; for _ in $(seq 1 12); do sleep 10; v=$(ap04_print_vap); [[ "$v" == vap=up* ]] && break; done
echo "A: AP04 VDHPRINT $v (before $V0)"
if [[ "$v" != vap=up* ]] || ! canary_house A; then
  rollback_a; canary_house rollback-A || true
  event rolled_back "{\"step\":\"A canary failed (AP04 $v), VDHPRINT back to AP03-printer\"}"; exit 1; fi
event executed "{\"step\":\"A: VDHPRINT on AP04-printer+AP03-printer\",\"readback\":\"ok, other-field hash unchanged\",\"ap04\":\"$v\",\"house_before\":\"$C0\"}"

# ── step B ──
echo "B: PUT VDHFEMFLEX -> $(put_wlan "$WLAN_FEM_ID" "$FEM_B_BODY")"; sleep 5
FS1=$(wlan_state "$WLAN_FEM_ID" "$FEM_F"); echo "B readback: $FS1 (other-field hash before $FH0)"
if [ "${FS1%% *}" != "$FEM_B_STATE" ] || [ "${FS1##* }" != "$FH0" ]; then
  echo "B readback wrong"; rollback_b; rollback_a; event rolled_back '{"step":"B readback wrong, both back to before-state"}'; exit 1; fi
p=$(u1); [ "${p%% *}" = VDHFEMFLEX ] && echo "B: U1 still on VDHFEMFLEX, kick-sta $(kick_u1)"
if ! canary_house B; then
  rollback_b; rollback_a; canary_house rollback-B || true
  event rolled_back '{"step":"B household canary failed, both back to before-state"}'; exit 1; fi
if ! wait_u1_print; then
  rollback_b; rollback_a
  event rolled_back '{"step":"U1 not on VDHPRINT within 10 min after B, both back to before-state"}'; exit 1; fi
nc -z -G 3 -w 3 172.16.2.1 443 >/dev/null 2>&1 && c=open || c=closed
nc -z -G 3 -w 3 "$U1_IP" 7125 >/dev/null 2>&1 && m=open || m=closed
echo "after: U1 $(u1) | moonraker 7125 $m (control 172.16.2.1:443 $c) | clients $(counts) | VDHPRINT $(wlan_state "$WLAN_PRINT_ID" "$PRINT_F") | VDHFEMFLEX $(wlan_state "$WLAN_FEM_ID" "$FEM_F")"
date -u +%FT%TZ > "$STATE/done-$RUN_DATE"
event validated "{\"step\":\"A+B done\",\"u1\":\"VDHPRINT $U1_IP fluidd 200\",\"moonraker_7125\":\"$m\",\"control\":\"$c\",\"next\":\"UnifiClientOffExpectedSsid must resolve\"}"
exit 0
