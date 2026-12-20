#!/usr/bin/env bash
# Gate for a Home Assistant change on the twin (design section 4, T1 and T2, T3-lite).
# Usage: twin-check.sh [--baseline FILE]   (Mini, kubectl from mise; credentials in ~/.ha-twin/admin.env)
# T1 check_config, T2 /api/config RUNNING + location TWIN, T3-lite unavailable/unknown count
# not above the baseline file (first run writes it). Exit 0 only when all pass.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
BASE=${2:-$HOME/.ha-twin/baseline.json}
. "$HOME/.ha-twin/admin.env"
fail=0
echo "== T1 check_config"
out=$(kubectl -n ha-twin exec deploy/ha-twin -- python3 -m homeassistant --script check_config -c /config 2>&1); rc=$?
out=$(printf '%s' "$out" | sed 's/\x1b\[[0-9;]*m//g')
# The exit code decides (Argus V3); the text scan stays as a second net.
if [ "$rc" -ne 0 ] || echo "$out" | grep -q -E "^(ERROR|Failed config)|Invalid config"; then echo "check_config rc=$rc"; echo "$out" | tail -8 | cut -c1-200; fail=1; else echo pass; fi
echo "== T2 RUNNING"
# Credentials go over stdin (printf is a builtin): never in an argv, so never in ps (Argus V3).
res=$(printf '%s\n%s\n' "$TWIN_USER" "$TWIN_PASS" | kubectl -n ha-twin exec -i deploy/ha-twin -- python3 -c "$(cat "$HERE/twin-check.py")" 2>&1 | tail -1)
echo "$res"; echo "$res" | grep -q '"state": "RUNNING"' || fail=1
echo "== T3-lite unavailable vs baseline"
n=$(echo "$res" | python3 -c 'import json,sys;print(json.loads(sys.stdin.read())["unavailable_or_unknown"])' 2>/dev/null || echo -1)
if [ -f "$BASE" ]; then b=$(python3 -c 'import json;print(json.load(open("'"$BASE"'"))["unavailable_or_unknown"])'); echo "now=$n baseline=$b"; [ "$n" -le "$b" ] || fail=1
  ne=$(echo "$res" | python3 -c "import json,sys;print(json.loads(sys.stdin.read())[\"entities\"])" 2>/dev/null || echo 0); be=$(python3 -c "import json;print(json.load(open(\"$BASE\"))[\"entities\"])"); echo "entities now=$ne baseline=$be"; [ "$ne" -ge "$be" ] || fail=1
else echo "$res" > "$BASE"; echo "baseline written ($n)"; fi
[ $fail -eq 0 ] && echo "TWIN PASS" || echo "TWIN FAIL"
exit $fail
