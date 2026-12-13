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
#        0b  only if 0a did not fix it: restart AP03 (a full AP reboot, its 5 GHz clients move to other APs).
#            wq-375: the 08-12 night POST got http=422 because it was sent while AP03 was still mid-provision
#            (stat/device state=5 right after 0a; the AP also drops informs every few minutes). So now:
#              1. wait up to 300 s until AP03 is state=1 AND integration state ONLINE;
#              2. integration POST devices/<AP03 integration UUID>/actions {"action":"RESTART"} (body per the
#                 11.1.61 OpenAPI spec, api-docs/integration.json);
#              3. if that is not http 200, or AP03 uptime does not reset within 240 s, and only once AP03 is back
#                 online (wq-376; else no fallback): legacy
#                 cmd/devmgr {cmd:restart, mac, reboot_type:soft} (same key, same path as the proven force-provision).
#            "Restarted" is proven ONLY by AP03 uptime going below its pre-restart value, never by an HTTP code.
#            Then wifi0 RUN within 600 s.
#        0c  opt-in only (WITH_POE=1), only if wifi0 is still not RUN after 0b: PoE power-cycle of AP03's switch
#            port (VDHSW03 US-8 port 8, poe_mode passthrough; mapping re-checked live via LLDP before the write).
#            Integration ports/8/actions {"action":"POWER_CYCLE"} first; the integration API reports poe:null on
#            that passthrough port, so if it is not http 200 or no uptime reset in 240 s: legacy
#            cmd/devmgr {cmd:power-cycle, mac:<VDHSW03>, port_idx:8}. Then wifi0 RUN within 600 s.
#        Every action response is written, projected to status/code/message/requestId (or meta rc/msg) only, to
#        $EVID/<chg>-<run-ts>-<step>.json. No device/wlanconf object is stored.
#        Then the U1 gets up to 300 s to return by itself, with one kick-sta at 120 s.
#        Nothing to roll back: no config is written. If AP03 does not recover the run STOPS and is reported;
#        no A/B on top of a broken AP. Every write in step 0 re-checks the 03:00-05:00 window first.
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
#   env: RUN_DATE=YYYYMMDD (local night, REQUIRED for run), FORCE_A=1, WITH_B=1, WITH_POE=1, EVID=<dir>,
#        CTRL_VERSION_OK, MIN_UP, TOL_TOTAL/TOL_AP/TOL_FEM
set -uo pipefail
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
CHG=chg-2026-12-07-003
OPSLOG=/Users/sheijden/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh
B=https://172.16.2.1/proxy/network
K=$(cat /Users/sheijden/Code/homelab-migration/config/unifi-api-key)
RUN_DATE=${RUN_DATE:-}   # wq-375: no default; a stale default nearly re-armed a finished night
CTRL_VERSION_OK=${CTRL_VERSION_OK:-11.1.65}   # Hermod review 13-12: 11.1.65 notes + live OpenAPI, no devmgr/actions/wlanconf delta
MIN_UP=${MIN_UP:-1800}
FORCE_A=${FORCE_A:-0}; WITH_B=${WITH_B:-0}; WITH_POE=${WITH_POE:-0}
EVID=${EVID:-$HOME/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-07-103}   # private, not the repo
RUN_TS=$(date -u +%Y%m%dT%H%M%SZ)   # evidence files are unique per run (write-once)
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
# AP03 uplink, measured 2026-12-08 ~04:30Z: VDHSW03 (US-8, fw 7.6.11) port 8, LLDP chassis = AP03, poe passthrough
SW_NAME=VDHSW03; SW_MAC=18:e8:29:ef:3f:af; SW_IID=7a4ab7f6-db1e-3705-aded-b7757b7bc53c; SW_PORT=8

# get <path>: JSON body on stdout if HTTP 200 (kept in memory only, never written to disk), else return 1
get() { local out code; out=$(curl -sk --max-time 30 -w $'\n%{http_code}' -H "X-API-KEY: $K" "$B/$1") || return 1
  code=${out##*$'\n'}; [ "$code" = 200 ] || { echo "http $code ${1%%\?*}" > "$STATE/last-read"; return 1; }; printf '%s' "${out%$'\n'*}"; }
py() { python3 -I -c "$@"; }
# event: on failure keep opslog's own STOP line + the payload (ours, no secrets) in the evidence so Atlas can replay it
event() { [ "$MODE" = --dry-run ] && return 0; local e
  e=$("$OPSLOG" change event "$CHG" "$1" --actor infra-ops --payload-json "$2" 2>&1 >/dev/null) && return 0
  e=$(printf '%s' "$e" | grep 'opslog:' | tail -1); echo "(opslog event $1 not written: ${e:-no message})"
  printf '%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "${e:-no message}" "$2" >> "$EVID/$CHG-$RUN_TS-opslog-unwritten.tsv"; }
# act <label> <path> <json body>: POST; the response is projected (no other field kept) into
# $EVID/$CHG-$RUN_TS-<label>.json; prints "http=<code> code=<error code> | <controller text>" (console only)
# wq-376: opslog events (public) carry only the code part: ecode "<act output>"
ecode() { printf '%s' "${1%% |*}"; }
act() { local out code f
  out=$(curl -sk --max-time 30 -X POST -H "X-API-KEY: $K" -H 'Content-Type: application/json' -d "$3" -w $'\n%{http_code}' "$B/$2") || out=$'\n000'
  code=${out##*$'\n'}; f="$EVID/$CHG-$RUN_TS-$1.json"
  printf '%s' "${out%$'\n'*}" | py '
import json,sys,hashlib,datetime
raw=sys.stdin.buffer.read(); code,label,path,req=sys.argv[1:5]
rec={"ts":datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),"step":label,"http":code,
     "path":"/proxy/network/"+path,"request":json.loads(req),"body_bytes":len(raw),"body_sha12":hashlib.sha256(raw).hexdigest()[:12]}
try: d=json.loads(raw) if raw.strip() else None
except Exception: d="unparsed"
if isinstance(d,dict) and "meta" in d:
  m=d.get("meta") or {}; rec["meta"]={k:m.get(k) for k in ("rc","msg")}; rec["data_len"]=len(d.get("data") or [])
elif isinstance(d,dict):
  rec["error"]={k:d.get(k) for k in ("statusCode","statusName","code","message","timestamp","requestPath","requestId") if k in d}
  rec["other_keys"]=sorted(k for k in d if k not in rec["error"])
else: rec["body"]="empty" if d is None else "non-json"
json.dump(rec,sys.stdout,sort_keys=True); sys.stdout.write("\n")
e=rec.get("error") or rec.get("meta") or {}
import re
ec=str(e.get("code") or e.get("statusName") or (e.get("msg") if e.get("rc")!="ok" else e.get("rc")) or rec.get("body") or "none")
ec=ec if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}",ec) else "unparsed"
sys.stderr.write(("http=%s code=%s | %s" % (code, ec, " ".join(str(v) for v in e.values()))).replace(chr(34),chr(39)).replace(chr(92),"/")[:240]+"\n")' "$code" "$1" "$2" "$3" 2>&1 >"$f" | tail -1; }
in_window() { local h; h=$((10#$(date +%H))); [ "$h" -ge 3 ] && [ "$h" -lt 5 ]; }
istate() { get "integration/v1/sites/$SITE_ID/devices/$AP03_IID" | py 'import json,sys;print(json.load(sys.stdin).get("state"))' 2>/dev/null || echo readfail; }
upof() { local u; u=${1#*up=}; u=${u%% *}; [[ "$u" =~ ^[0-9]+$ ]] && echo "$u" || echo -1; }
# wait_online <s>: AP03 stat/device state=1 AND integration state ONLINE (the 08-12 422 was sent at state=5)
wait_online() { local i s; for i in $(seq 1 $(($1/10))); do s=$(ap "$AP03_MAC")
    [[ "$s" == state=1\ * ]] && [ "$(istate)" = ONLINE ] && { echo "AP03 ready after $(((i-1)*10)) s: $s"; return 0; }; sleep 10; done
  echo "AP03 NOT ready after $1 s: $(ap "$AP03_MAC") integration=$(istate)"; return 1; }
# wait_reboot <uptime before> <s>: proof of a restart = AP03 uptime below its pre-restart value
wait_reboot() { local i s u; for i in $(seq 1 $(($2/10))); do sleep 10; s=$(ap "$AP03_MAC"); u=$(upof "$s")
    [ "$u" -ge 0 ] && [ "$u" -lt "$1" ] && { echo "AP03 REBOOTED (uptime $1 -> $u) after $((i*10)) s"; return 0; }; done
  echo "AP03 did NOT reboot within $2 s: $(ap "$AP03_MAC")"; return 1; }
wait_radio() { local i; s=""; for i in $(seq 1 $(($1/10))); do sleep 10; s=$(ap "$AP03_MAC"); radio_ok "$s" && return 0; done; return 1; }
# poe_port: "<switch mac> <port of AP03 by LLDP> <poe_enable> <poe_mode>" from stat/device (in memory)
poe_port() { get api/s/default/stat/device | py '
import json,sys
for d in json.load(sys.stdin)["data"]:
  if d.get("mac")==sys.argv[1]:
    l=[x.get("local_port_idx") for x in d.get("lldp_table",[]) if (x.get("chassis_id") or "").lower()==sys.argv[2]]
    p=[x for x in d.get("port_table",[]) if l and x.get("port_idx")==l[0]]; p=p[0] if p else {}
    print(d.get("mac"), l[0] if l else "none", p.get("poe_enable"), p.get("poe_mode")); break
else: print("none")' "$SW_MAC" "$AP03_MAC" 2>/dev/null || echo readfail; }
rc_of() { py 'import json,sys,re   # wq-376: rc + api.err.* code only, never free controller text
try: m=json.load(sys.stdin)["meta"]; c=str(m.get("msg") or ""); print(m.get("rc"), c if re.fullmatch(r"api\.[A-Za-z0-9_.]{1,60}",c) else "")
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
chk "device $SW_NAME" "$(idev "$SW_NAME")" "$SW_IID $SW_MAC"
POE0=$(poe_port)   # only gates 0c: a mismatch disables the PoE cycle, it does not stop the run
if [ "$POE0" = "$SW_MAC $SW_PORT True passthrough" ] || [ "$POE0" = "$SW_MAC $SW_PORT True auto" ]; then POE_OK=1; else POE_OK=0; fi
echo "poe: AP03 uplink by LLDP '$POE0' (expect $SW_MAC $SW_PORT True passthrough|auto) -> 0c possible=$POE_OK"
if [ "$MODE" != --dry-run ]; then mkdir -p "$EVID" && [ -w "$EVID" ] || { echo "stop: evidence dir $EVID not writable; nothing changed"; exit 2; }; fi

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
                   && echo "  0b: if not RUN: wait <=300 s for AP03 state=1 + integration ONLINE (now: $(ap "$AP03_MAC" | cut -d' ' -f1) integration=$(istate))," \
                   && echo "      POST integration/v1/sites/$SITE_ID/devices/$AP03_IID/actions {action:RESTART}; proof = uptime reset within 240 s" \
                   && echo "      else POST cmd/devmgr {cmd:restart, mac:$AP03_MAC, reboot_type:soft}; proof = uptime reset within 240 s" \
                   && echo "      then wait 600 s for 2g=RUN; household canary 5 min" \
                   && echo "  0c (only WITH_POE=1, now $WITH_POE; possible=$POE_OK): if 2g still not RUN: POST integration/v1/sites/$SITE_ID/devices/$SW_IID/interfaces/ports/$SW_PORT/actions {action:POWER_CYCLE}" \
                   && echo "      else POST cmd/devmgr {cmd:power-cycle, mac:$SW_MAC, port_idx:$SW_PORT}; proof = AP03 uptime reset within 240 s; 2g=RUN within 600 s" \
                   && echo "      every action response projected to $EVID/$CHG-<run-ts>-<step>.json (dir writable: $([ -w "$EVID" ] && echo yes || echo NO))" \
                   && echo "      then U1 300 s to return (one kick-sta at 120 s); AP03 not recovered = STOP, report"
  echo "  A (only if U1 still not on VDHPRINT, or FORCE_A=1): PUT rest/wlanconf/$WLAN_PRINT_ID $PRINT_A_BODY; readback $PRINT_A_STATE + other-field hash $PH0; AP04 vapPRINT up; canary 5 min; rollback $PRINT_BEFORE_BODY"
  echo "  B (only with WITH_B=1): PUT rest/wlanconf/$WLAN_FEM_ID $FEM_B_BODY; readback $FEM_B_STATE + other-field hash $FH0; kick-sta; canary; U1 VDHPRINT $U1_IP Fluidd 200 in 600 s; rollback $FEM_BEFORE_BODY then A"
  echo "  run gate: local date ${RUN_DATE:-UNSET (run refuses)}, 03:00-05:00 (now $(date +%Y%m%d) $(date +%H:%M))"
  if [ "$fail" = 0 ]; then echo "dry run: preconditions OK"; else echo "dry run: preconditions NOT met (a run would stop here, nothing changed)"; fi
  exit 0
fi

[[ "$RUN_DATE" =~ ^20[0-9]{6}$ ]] || { echo "refused: RUN_DATE=YYYYMMDD is required for run" >&2; exit 64; }
[ -e "$STATE/done-$RUN_DATE" ] &&{ echo "already done: $(cat "$STATE/done-$RUN_DATE")"; exit 0; }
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
    # 0b: restart, proven by an uptime reset; integration first (only once ONLINE), legacy devmgr as fallback
    rb=0; how=none; r1=skipped; r2=skipped
    in_window || { echo "STOP: window closed before 0b"; event executed '{"step":"0b not started: window closed"}'; exit 1; }
    wait_online 300; UPB=$(upof "$(ap "$AP03_MAC")")
    if [ "$UPB" -lt 0 ]; then echo "STOP: AP03 uptime unreadable, a restart could not be proven"; event executed '{"step":"0b not started: AP03 uptime unreadable"}'; exit 1; fi
    if [ "$(istate)" = ONLINE ]; then
      r1=$(act 0b-restart-integration "integration/v1/sites/$SITE_ID/devices/$AP03_IID/actions" '{"action":"RESTART"}')
      echo "0b RESTART AP03 (integration): $r1"
      [[ "$r1" == http=200* ]] && wait_reboot "$UPB" 240 && { rb=1; how=integration; }
    else echo "0b integration RESTART skipped: AP03 integration state $(istate), not ONLINE"; fi
    if [ "$rb" = 0 ]; then
      in_window || { echo "STOP: window closed before 0b legacy restart"; event executed "{\"step\":\"0b stopped: window closed\",\"integration\":\"$(ecode "$r1")\"}"; exit 1; }
      if wait_online 120; then   # wq-376: no fallback restart before AP03 is back online
        r2=$(act 0b-restart-legacy api/s/default/cmd/devmgr "{\"cmd\":\"restart\",\"mac\":\"$AP03_MAC\",\"reboot_type\":\"soft\"}")
        echo "0b RESTART AP03 (legacy devmgr): $r2"
        wait_reboot "$UPB" 240 && { rb=1; how=legacy; }
      else r2="skipped: AP03 not back online"; echo "0b legacy restart $r2"; fi
    fi
    s=$(ap "$AP03_MAC"); [ "$rb" = 1 ] && { wait_radio 600; echo "0b readback AP03: $s"; }
    event executed "{\"step\":\"0b restart AP03\",\"rebooted\":$rb,\"via\":\"$how\",\"integration\":\"$(ecode "$r1")\",\"legacy\":\"$(ecode "$r2")\",\"ap03\":\"$s\"}"
    # 0c: opt-in PoE power-cycle of AP03's switch port (cold boot), only if the radio is still not RUN
    if ! radio_ok "$s" && [ "$WITH_POE" = 1 ]; then
      POE1=$(poe_port); UPC=$(upof "$(ap "$AP03_MAC")"); pc=0; how=none; r3=skipped; r4=skipped
      if [ "$POE1" != "$POE0" ] || [ "$POE_OK" != 1 ] || [ "$UPC" -lt 0 ]; then echo "0c skipped: LLDP/PoE mapping now '$POE1' (before '$POE0', ok=$POE_OK) or uptime unreadable"
      elif ! in_window; then echo "0c skipped: window closed"
      else
        r3=$(act 0c-powercycle-integration "integration/v1/sites/$SITE_ID/devices/$SW_IID/interfaces/ports/$SW_PORT/actions" '{"action":"POWER_CYCLE"}')
        echo "0c POWER_CYCLE $SW_NAME port $SW_PORT (integration): $r3"
        [[ "$r3" == http=200* ]] && wait_reboot "$UPC" 240 && { pc=1; how=integration; }
        if [ "$pc" = 0 ] && in_window; then
          if wait_online 120; then   # wq-376: no fallback cycle before AP03 is back online
            r4=$(act 0c-powercycle-legacy api/s/default/cmd/devmgr "{\"cmd\":\"power-cycle\",\"mac\":\"$SW_MAC\",\"port_idx\":$SW_PORT}")
            echo "0c power-cycle $SW_NAME port $SW_PORT (legacy devmgr): $r4"
            wait_reboot "$UPC" 240 && { pc=1; how=legacy; }
          else r4="skipped: AP03 not back online"; echo "0c legacy power-cycle $r4"; fi
        fi
        s=$(ap "$AP03_MAC"); [ "$pc" = 1 ] && { wait_radio 600; echo "0c readback AP03: $s"; }
      fi
      event executed "{\"step\":\"0c PoE cycle AP03\",\"cycled\":$pc,\"via\":\"$how\",\"integration\":\"$(ecode "$r3")\",\"legacy\":\"$(ecode "$r4")\",\"ap03\":\"$s\"}"
      [ "$pc" = 1 ] && rb=1
    fi
    if ! radio_ok "$s"; then
      [ "$rb" = 1 ] && why="AP03 rebooted but 2.4 GHz still not RUN: hardware/firmware issue" || why="no restart took effect (see $EVID/$CHG-$RUN_TS-*.json)"
      event executed "{\"step\":\"step 0 did not restore 2.4 GHz, run stopped\",\"why\":\"$why\",\"ap03\":\"$s\"}"
      echo "STOP: $why; no A/B on top"; exit 1; fi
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
