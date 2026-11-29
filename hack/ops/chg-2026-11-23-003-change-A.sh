#!/usr/bin/env bash
# chg-2026-11-23-003 change A (tsk-2026-11-26-105): floor-pump automation demand_off hold 15 -> 45 min between
# 06:00 and 07:30 local. Outside that window the 15 min stays. Reason: Tado resets woonkamer demand to 0 at ~06:17-06:21
# local for 30-60 min (04-0620-pause-cause); with the pump off the slab stops moving heat and the room dips (18.7 on 29-11).
#
#   chg-2026-11-23-003-change-A.sh apply | rollback | check-morning [YYYY-MM-DD] | watchdog | canary YYYY-MM-DD | diff
#
# apply          preflight (beheer on, live == backup, demand>0 => pump on), POST new config, reload this automation,
#                read back live == new and state on. Readback mismatch -> automatic rollback.
# rollback       POST backup config, reload, read back live == backup and state on.
# check-morning  READ-ONLY. HA history for the given UTC date (default today). PASS needs all three:
#                (1) no pump on->off in 05:00-06:30Z, unless demand was <1 for >=45 min before it (= designed off);
#                (2) climate.woonkamer current_temperature >= 18.8 from 05:00Z through 07:00:59Z;
#                (3) pump draws >10 W while demand >0 (3 min latency allowance after each demand onset,
#                    fail = 3 or more consecutive failing minutes).
#                Exit 0 PASS, 1 FAIL, 2 INCONCLUSIVE (missing data).
# watchdog       READ-ONLY. Trips (exit 1) if beheer automation is not 'on', input_boolean.vloerpomp_storing is on,
#                persistent notification vloerpomp_watchdog exists, or the last 5 minutes all had demand >0 with the
#                pump off or <=10 W. These are the conditions of automation.vloerverwarmingspomp_watchdog plus its
#                fault flag, evaluated live instead of once a day at 12:00.
# canary         apply must already have run. Holds the CMDB lock, runs watchdog every 5 min until 08:05 local on the
#                given date, then check-morning. Rollback on watchdog trip, FAIL or INCONCLUSIVE (keep only on proven PASS).
#
# Never switches switch.stroomblok_6 (feedback tado-delay-pump). Token via fd only (wq-076). No rm (AGR-121).
# Note: a save/reload re-arms the numeric_state triggers; they fire only on a NEW crossing. If demand is 0 and the
# pump is on at reload time, the pump stays on until the next demand cycle. Harmless, and never corrected by hand.
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-23-003
TSK=tsk-2026-11-26-105
CMDB=ha.automation.vloerverwarmingspomp
AID=1744728869124
EVD=$REPO/ops/evidence/$CHG
BACKUP=$EVD/05-change-A-backup-20261129T104410Z.json
NEW=$EVD/06-change-A-new-20261129T104503Z.json
HA=${HA_URL:-http://172.16.2.237:8123/api}
TOKEN_FILE=${HA_TOKEN_FILE:-$HOME/Code/homelab-migration/config/hasskey}
HACLI=$HOME/Code/homelab-migration/ha-cli.sh
WORK=$(mktemp -d "${TMPDIR:-/private/tmp}/chg-2026-11-23-003-A.XXXXXX")
export TZ_LOCAL=Europe/Amsterdam

_auth() { printf 'Authorization: Bearer %s\n' "$(cat "$TOKEN_FILE")"; }
_get()  { curl -fsS --max-time 30 -H @<(_auth) "$HA$1"; }
_post() { curl -fsS --max-time 30 -H @<(_auth) -H 'Content-Type: application/json' -X POST --data-binary "@$2" "$HA$1"; }
stamp() { date -u +%Y%m%dT%H%M%SZ; }
log()   { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*"; }
event() {  # event <json payload>  -> one change-log line
  (cd "$REPO" && ./ops/ops change event "$CHG" executed --actor ha-engineer --payload-json "$1") >/dev/null
}
wo() {  # write-once evidence path
  local p="$EVD/$1"; [ ! -e "$p" ] || { echo "evidence exists: $p" >&2; exit 3; }; printf '%s' "$p"
}

live_cfg() { _get "/config/automation/config/$AID" | jq -S .; }
same_as()  { diff -q <(live_cfg) <(jq -S . "$1") >/dev/null; }
beheer_state() { _get /states/automation.vloerverwarmingspomp_beheer | jq -r .state; }

save_and_reload() {  # save_and_reload <config.json>
  _post "/config/automation/config/$AID" "$1" | jq -e '.result=="ok"' >/dev/null
  sleep 3
  printf '{"id":"%s"}' "$AID" > "$WORK/reload.json"
  _post /services/automation/reload "$WORK/reload.json" >/dev/null
  sleep 5
}

cmd_diff() { diff <(live_cfg) <(jq -S . "$NEW") && echo "live == NEW" || { diff -q <(live_cfg) <(jq -S . "$BACKUP") >/dev/null && echo "live == BACKUP"; }; }

cmd_apply() {
  [ "$(beheer_state)" = on ] || { log "ABORT: beheer automation not on"; exit 1; }
  if same_as "$NEW"; then log "already applied"; return 0; fi
  same_as "$BACKUP" || { log "ABORT: live config drifted from backup; re-take backup first"; exit 1; }
  local dem pump
  dem=$(_get /states/sensor.woonkamer_verwarmen | jq -r .state)
  pump=$(_get /states/switch.stroomblok_6 | jq -r .state)
  if awk -v d="$dem" 'BEGIN{exit !(d+0>0)}' && [ "$pump" != on ]; then
    log "ABORT: demand $dem but pump $pump (do NOT hand-switch; wait for the automation)"; exit 1
  fi
  log "pre: demand=$dem pump=$pump; saving NEW"
  save_and_reload "$NEW"
  if same_as "$NEW" && [ "$(beheer_state)" = on ]; then
    log "apply readback PASS (live == NEW, state on)"
    event "{\"step\":\"change A applied\",\"readback\":\"live==new, state on\",\"pre\":{\"demand\":\"$dem\",\"pump\":\"$pump\"},\"tsk\":\"$TSK\"}"
  else
    log "apply readback FAIL -> rollback"; cmd_rollback; exit 1
  fi
}

cmd_rollback() {
  save_and_reload "$BACKUP"
  if same_as "$BACKUP" && [ "$(beheer_state)" = on ]; then
    log "rollback readback PASS (live == BACKUP, state on)"
    event "{\"step\":\"change A rolled back\",\"readback\":\"live==backup, state on\",\"tsk\":\"$TSK\"}"
  else
    log "rollback readback FAIL: restore manually from $BACKUP"
    event "{\"step\":\"change A rollback readback FAIL\",\"tsk\":\"$TSK\"}"
    exit 1
  fi
}

# fetch <start ISO Z> <end ISO Z> -> $WORK/hist.json (minimal) and $WORK/clim.json (with attributes)
fetch() {
  local ents=sensor.woonkamer_verwarmen,switch.stroomblok_6,sensor.stroomblok_electric_consumption_w_6,sensor.thuis_buitentemperatuur
  _get "/history/period/$1?end_time=$2&filter_entity_id=$ents&minimal_response&no_attributes" > "$WORK/hist.json"
  _get "/history/period/$1?end_time=$2&filter_entity_id=climate.woonkamer" > "$WORK/clim.json"
}

analyse() {  # analyse <mode morning|watch> <date>
  python3 -I - "$1" "$2" "$WORK/hist.json" "$WORK/clim.json" <<'PY'
import json, sys
from datetime import datetime, timedelta, timezone
mode, day, hp, cp = sys.argv[1:5]
UTC = timezone.utc
def ts(s): return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(UTC)
series = {}
for lst in json.load(open(hp)):
    if not lst: continue
    eid = lst[0]["entity_id"]
    series[eid] = [(ts(x.get("last_changed") or x["last_updated"]), x["state"]) for x in lst]
clim = []
for lst in json.load(open(cp)):
    for x in lst:
        a = x.get("attributes", {})
        clim.append((ts(x["last_changed"] if "last_changed" in x else x["last_updated"]), a.get("current_temperature"), a.get("temperature")))
def at(s, t):
    v = None
    for (u, val) in s:
        if u <= t: v = val
        else: break
    return v
def num(v, d=None):
    try: return float(v)
    except (TypeError, ValueError): return d
need = ["sensor.woonkamer_verwarmen", "switch.stroomblok_6", "sensor.stroomblok_electric_consumption_w_6"]
missing = [e for e in need if e not in series] + ([] if clim else ["climate.woonkamer"])
if missing:
    print("INCONCLUSIVE missing history:", ",".join(missing)); sys.exit(2)
dem, sw, pw = (series[e] for e in need)
def minute_fail(t):
    d = num(at(dem, t), 0)
    if d <= 0: return False
    # latency allowance: skip 3 min after demand went from <1 to >0
    onset = None
    prev = None
    for (u, val) in dem:
        if u > t: break
        if num(prev, 0) < 1 <= num(val, 0) or (num(prev, 0) <= 0 < num(val, 0)): onset = u
        prev = val
    if onset and t - onset < timedelta(minutes=3): return False
    return at(sw, t) != "on" or num(at(pw, t), 0) <= 10
if mode == "watch":
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    fails = [minute_fail(now - timedelta(minutes=i)) for i in range(5)]
    print("watch: last5 demand-but-no-pump minutes =", sum(fails)); sys.exit(1 if all(fails) else 0)
D = datetime.fromisoformat(day).replace(tzinfo=UTC)
w0, w1 = D.replace(hour=5), D.replace(hour=6, minute=30)
r1 = D.replace(hour=7, minute=1)
verdict = 0
# (1) pump-off events
offs = [u for (u, v), (u0, v0) in zip(sw[1:], sw[:-1]) if v0 == "on" and v == "off" and w0 <= u < w1]
for u in offs:
    t, zero_since = u, None
    while t > u - timedelta(hours=3):
        if num(at(dem, t), 1) >= 1: break
        zero_since = t; t -= timedelta(minutes=1)
    held = (u - zero_since).total_seconds() / 60 if zero_since else 0
    ok = held >= 44.5
    print(f"pump off {u:%H:%M:%S}Z after demand<1 for {held:.0f} min: {'designed (>=45)' if ok else 'FAIL (<45)'}")
    if not ok: verdict = 1
if not offs: print("pump off 05:00-06:30Z: none (PASS)")
# (2) room
temps = [(u, num(c)) for (u, c, _) in clim if num(c) is not None]
inwin = [v for (u, v) in temps if w0 <= u < r1]
start = [v for (u, v) in temps if u <= w0][-1:]
vals = start + inwin
if not vals: print("INCONCLUSIVE no room temperature"); sys.exit(2)
mn = min(vals)
print(f"room min 05:00-07:00:59Z = {mn} ({'PASS' if mn >= 18.8 else 'FAIL'} >=18.8)")
if mn < 18.8: verdict = 1
# (3) power while demand
run = worst = bad = 0
t = w0
while t < D.replace(hour=7):
    if minute_fail(t): run += 1; bad += 1; worst = max(worst, run)
    else: run = 0
    t += timedelta(minutes=1)
print(f"demand>0 minutes with pump off or <=10 W: {bad}, longest run {worst} ({'PASS' if worst < 3 else 'FAIL'})")
if worst >= 3: verdict = 1
# context: NACHTBOOST (outside <2 C) and target
out = [num(v) for (u, v) in series.get("sensor.thuis_buitentemperatuur", []) if num(v) is not None]
tg = [g for (u, _, g) in clim if g is not None]
print(f"context: outside min {min(out) if out else 'n/a'} (NACHTBOOST needs <2), target values seen {sorted(set(tg))}")
dm = [num(v, 0) for (u, v) in dem if w0 <= u < r1]
print(f"context: demand values 05:00-07:00Z min {min(dm) if dm else 'n/a'} max {max(dm) if dm else 'n/a'}")
print("VERDICT", "PASS" if verdict == 0 else "FAIL"); sys.exit(verdict)
PY
}

cmd_check_morning() {
  local day=${1:-$(date -u +%F)}
  fetch "${day}T03:30:00Z" "${day}T07:05:00Z"
  analyse morning "$day"
}

cmd_watchdog() {
  local trip=0 b f n
  b=$(beheer_state); f=$(_get /states/input_boolean.vloerpomp_storing | jq -r .state)
  [ "$b" = on ] || { log "TRIP beheer=$b"; trip=1; }
  [ "$f" != on ] || { log "TRIP vloerpomp_storing=on"; trip=1; }
  if n=$("$HACLI" ws persistent_notification/get '{}' 2>/dev/null | jq '[.result[]? | select(.notification_id=="vloerpomp_watchdog")] | length'); then
    [ "$n" = 0 ] || { log "TRIP persistent notification vloerpomp_watchdog"; trip=1; }
  else log "note: persistent-notification read failed (not a trip)"; fi
  fetch "$(date -u -v-20M +%FT%TZ)" "$(date -u +%FT%TZ)"
  analyse watch "$(date -u +%F)" || { log "TRIP demand>0 for 5 min with pump off/<=10 W"; trip=1; }
  return $trip
}

cmd_canary() {
  local day=${1:?canary needs the UTC date of the morning, e.g. 2026-11-30}
  local endz=${day}T07:05:00Z out
  out=$(wo "07-change-A-canary-$(stamp).txt")
  exec > >(tee -a "$out") 2>&1
  log "canary start $CHG change A, morning $day, ends $endz (08:05 local)"
  cmd_diff | grep -q 'live == NEW' || { log "ABORT: change A not live"; exit 1; }
  (cd "$REPO" && ./ops/ops lock acquire "$CMDB" --by ha-engineer --reason "$CHG change A canary") || { log "ABORT: lock held"; exit 1; }
  local rc=0
  while [ "$(date -u +%s)" -lt "$(date -u -j -f %FT%TZ "$endz" +%s)" ]; do
    if ! cmd_watchdog; then log "watchdog tripped -> rollback"; rc=1; break; fi
    sleep 300
  done
  if [ $rc = 0 ]; then
    cmd_check_morning "$day" || rc=$?
  fi
  if [ $rc = 0 ]; then
    log "canary PASS: change A stays"
    event "{\"step\":\"change A canary PASS\",\"morning\":\"$day\",\"evidence\":\"${out#$REPO/}\",\"tsk\":\"$TSK\"}"
  else
    log "canary rc=$rc (1 FAIL/trip, 2 inconclusive) -> rollback"
    event "{\"step\":\"change A canary FAIL rc=$rc\",\"morning\":\"$day\",\"evidence\":\"${out#$REPO/}\",\"tsk\":\"$TSK\"}"
    cmd_rollback || true
  fi
  (cd "$REPO" && ./ops/ops lock release "$CMDB") || true
  return $rc
}

sub=${1:-}; shift || true
case "$sub" in
  apply) cmd_apply ;;
  rollback) cmd_rollback ;;
  check-morning) cmd_check_morning "$@" ;;
  watchdog) cmd_watchdog ;;
  canary) cmd_canary "$@" ;;
  diff) cmd_diff ;;
  *) sed -n '2,24p' "$0"; exit 2 ;;
esac
