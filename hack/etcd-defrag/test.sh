#!/usr/bin/env bash
# Offline test of check.sh with made-up status output.
set -u
C=$(cd "$(dirname "$0")" && pwd)/check.sh
T=$(mktemp); trap 'rm -f "$T"' EXIT
head='NODE MEMBER DB SIZE IN USE LEADER RAFT INDEX RAFT TERM RAFT APPLIED INDEX LEARNER PROTOCOL STORAGE ERRORS'
row() { echo "172.16.2.$1 $2 240 MB 98 MB (40.00%) $3 $4 $5 $6 false 3.7.4 3.7.0 ${7:-}"; }
fail=0
run() { # name, expected rc, expected text, rows...
  local name=$1 want=$2 text=$3 out rc=0; shift 3
  { echo "$head"; for r in "$@"; do echo "$r"; done; } > "$T"
  out=$(bash "$C" --from "$T" 2>&1) || rc=$?
  if [ "$rc" = "$want" ] && echo "$out" | grep -q -- "$text"; then echo "ok   $name"; else echo "FAIL $name rc=$rc: $out"; fail=1; fi
}
a=$(row 84 id84 id84 5000 25 5000); b=$(row 85 id85 id84 5000 25 5000); c=$(row 86 id86 id84 5000 25 5000)
run healthy 0 "OK order: 172.16.2.85 172.16.2.86 172.16.2.84" "$a" "$b" "$c"
run leader-85 0 "OK order: 172.16.2.84 172.16.2.86 172.16.2.85" "$(row 84 id84 id85 5000 25 5000)" "$(row 85 id85 id85 5000 25 5000)" "$(row 86 id86 id85 5000 25 5000)"
run lagging 1 "lagging(172.16.2.85)" "$a" "$(row 85 id85 id84 5000 25 100)" "$c"
run missing 1 "members=2" "$a" "$b"
run duplicate 1 "members=" "$a" "$b" "$b"
run split-leader 1 "leader" "$a" "$b" "$(row 86 id86 id86 5000 25 5000)"
run foreign-leader 1 "leader" "$(row 84 id84 idX 5000 25 5000)" "$(row 85 id85 idX 5000 25 5000)" "$(row 86 id86 idX 5000 25 5000)"
run terms 1 "terms-differ" "$a" "$b" "$(row 86 id86 id84 5000 26 5000)"
run error 1 "bad-line" "$a" "$(row 85 id85 id84 5000 25 5000 broken)" "$c"
exit $fail
