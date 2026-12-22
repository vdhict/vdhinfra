#!/usr/bin/env bash
# tsk-2026-11-13-108: logscrub check on the v0.23.6 canary profiles. Counts only (never log text). Read-only.
#   tsk-2026-11-13-108-logscrub-check.sh [profile ...]     default: test test-kind
# Per profile: lines of logs/agent.log since the pod's start that hold "conversation turn" or "cache hit"
# (Argus condition 6 wants 0 for both). Send a test question to the profile first, otherwise 0 proves nothing
# (before the fix 248 lines accrued since pod start). agent.log lines start "YYYY-MM-DD HH:MM:SS" in the pod TZ
# (Europe/Amsterdam); the pod start is converted to that.
set -uo pipefail
NS=family-ai
PROFILES=("$@"); [ ${#PROFILES[@]} -gt 0 ] || PROFILES=(test test-kind)
FAIL=0
for p in "${PROFILES[@]}"; do
  d="hermes-profiel-$p"
  start="$(kubectl -n $NS get pod -l "app.kubernetes.io/instance=$d" -o jsonpath='{.items[0].status.containerStatuses[?(@.name=="app")].state.running.startedAt}' 2>/dev/null)"
  [ -n "$start" ] || { echo "FAIL $d no running pod"; FAIL=1; continue; }
  local_start="$(TZ=Europe/Amsterdam date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$start" +'%Y-%m-%d %H:%M:%S' 2>/dev/null || TZ=Europe/Amsterdam date -d "$start" +'%Y-%m-%d %H:%M:%S')"
  out="$(kubectl -n $NS exec "deploy/$d" -c app -- sh -c '
    s="$1"; f=/opt/data/logs/agent.log
    [ -r "$f" ] || { echo "nolog"; exit 0; }
    awk -v s="$s" "substr(\$0,1,19) >= s" "$f" | awk "/conversation turn/{a++} /cache hit/{b++} END{print a+0, b+0, NR+0}"
  ' sh "$local_start" 2>/dev/null)"
  if [ "$out" = nolog ] || [ -z "$out" ]; then echo "FAIL $d agent.log unreadable"; FAIL=1; continue; fi
  set -- $out
  if [ "$1" = 0 ] && [ "$2" = 0 ]; then echo "PASS $d since $local_start: conversation_turn=0 cache_hit=0 lines=$3"
  else echo "FAIL $d since $local_start: conversation_turn=$1 cache_hit=$2 lines=$3"; FAIL=1; fi
done
exit $FAIL
