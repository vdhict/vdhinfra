#!/usr/bin/env bash
# Offline tests for chg-2026-11-24-003-gw-window-check.sh: fake clock (GW_NOW_EPOCH) + stat/device fixtures (GW_STATDEV_FILE).
# No network, no key. Fixtures go to a mktemp dir; nothing is deleted (AGR-121).
set -uo pipefail
H="$(cd "$(dirname "$0")" && pwd)"
V="$H/chg-2026-11-24-003-gw-window-check.sh"
D=$(mktemp -d "${TMPDIR:-/tmp}/gw-check-test.XXXXXX")
ep() { date -u -j -f '%Y-%m-%dT%H:%M:%SZ' "$1" +%s; }
N_0030=$(ep 2026-12-05T00:30:00Z); N_0045=$(ep 2026-12-05T00:45:00Z); N_0059=$(ep 2026-12-05T00:59:00Z)
N_0114=$(ep 2026-12-05T01:14:59Z); N_0115=$(ep 2026-12-05T01:15:00Z); N_0200=$(ep 2026-12-05T02:00:00Z)
gw() { printf '{"data":[{"type":"uap","model":"U7PRO","uptime":99999},{"type":"udm","model":"UDMPROMAX","version":"6.1.7.37215","uptime":%s}]}' "$1" > "$D/$2.json"; }
gw 20000 up-long          # started 5.6 h before the fake clock
gw 300 up-fresh           # restarted 5 min ago
gw 2700 up-45min          # at 02:00Z: started 01:15Z
printf '{"data":[{"type":"uap","model":"U7PRO","uptime":5}]}' > "$D/no-gw.json"
printf '{"data":[{"type":"udm","uptime":20000},{"type":"udm","uptime":20000}]}' > "$D/two-gw.json"
printf '{"data":[{"type":"udm","model":"UDMPROMAX"}]}' > "$D/no-uptime.json"
printf 'not json' > "$D/notjson.json"

pass=0; wrong=0; n=0
t() { # name want_rc must_have now fixture [args]
  local name=$1 want=$2 have=$3 now=$4 fx=$5; shift 5; n=$((n+1))
  local out="$D/out-$n" rc r=ok why=""
  env -i HOME="$HOME" PATH=/usr/bin:/bin:/opt/homebrew/bin GW_NOW_EPOCH="$now" GW_STATDEV_FILE="$D/$fx.json" bash "$V" "$@" > "$out" 2>&1; rc=$?
  [ "$rc" = "$want" ] || { r=WRONG; why="rc $rc"; }
  grep -qF -- "$have" "$out" || { r=WRONG; why="$why; missing '$have'"; }
  [ $r = ok ] && pass=$((pass+1)) || wrong=$((wrong+1))
  printf '%-5s %-56s want rc=%s got rc=%s %s\n' "$r" "$name" "$want" "$rc" "$why"
}
t "00:30Z, long uptime -> GO"                          0 "GW WINDOW CHECK: GO"                 "$N_0030" up-long
t "00:45:00Z -> WAIT (window start inclusive)"          3 "WAIT (inside the UDM self-update"    "$N_0045" up-long
t "00:59Z -> WAIT (no octal trap on 0059)"              3 "WAIT"                                "$N_0059" up-long
t "01:14:59Z -> WAIT"                                   3 "WAIT"                                "$N_0114" up-long
t "01:15:00Z -> GO (window end exclusive)"              0 "GW WINDOW CHECK: GO"                 "$N_0115" up-long
t "fresh restart (300 s) -> NO-GO"                      1 "NO-GO (uptime 300s < 900s"           "$N_0200" up-fresh
t "--since before the start -> NO-GO (reboot in run)"   1 "reboot during the run = environment" "$N_0200" up-45min --since 2026-12-04T23:20:00Z
t "--since after the start -> GO"                       0 "no gateway restart since"            "$N_0200" up-45min --since 2026-12-05T01:20:00Z
t "no gateway in answer -> NO-GO"                       1 "NO-GO (gateways in answer: 0)"       "$N_0200" no-gw
t "two gateways -> NO-GO"                               1 "NO-GO (gateways in answer: 2)"       "$N_0200" two-gw
t "no uptime field -> NO-GO"                            1 "NO-GO (no uptime)"                   "$N_0200" no-uptime
t "answer not JSON -> NO-GO"                            1 "NO-GO (answer is not JSON)"          "$N_0200" notjson
t "bad --since -> NO-GO"                                1 "NO-GO (--since is not ISO-8601)"     "$N_0200" up-long --since yesterday
t "missing fixture -> NO-GO"                            1 "NO-GO (fixture unreadable)"          "$N_0200" absent
n=$((n+1)); env -i PATH=/usr/bin:/bin bash "$V" x > "$D/out-$n" 2>&1; rc=$?
if [ "$rc" = 2 ]; then pass=$((pass+1)); r=ok; else wrong=$((wrong+1)); r=WRONG; fi; printf '%-5s %-56s got rc=%s\n' "$r" "bad argument -> usage rc 2" "$rc"
# the live path never puts the key in argv: the script text passes it via -H @<(...) only
n=$((n+1)); if grep -q 'H @<(printf' "$V" && ! grep -qE 'X-API-KEY: \$K|-H "X-API-KEY' "$V"; then pass=$((pass+1)); r=ok; else wrong=$((wrong+1)); r=WRONG; fi
printf '%-5s %-56s\n' "$r" "key only via process substitution, not argv"
echo "RESULT: $pass ok, $wrong wrong (fixtures in $D)"
[ "$wrong" -eq 0 ]
