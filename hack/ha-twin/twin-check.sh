#!/usr/bin/env bash
# Gate for a Home Assistant change on the twin (design section 4, T1 to T6; T7 is reported as SKIP).
# Usage: twin-check.sh [--baseline FILE | --baseline-only]   (Mini, kubectl from mise; credentials in ~/.ha-twin/admin.env)
# --baseline-only: no-op when the baseline was taken for the seed generation the twin holds now (gate-lib seed_id);
# otherwise a new seed has a new baseline: it is retaken on the clean twin (twin-apply.sh calls this BEFORE a change).
# T1 check_config, T2 /api/config RUNNING + location TWIN, T3-lite unavailable/unknown count
# not above the baseline file (first run writes it). Exit 0 only when all pass.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/gate-lib.sh"
MODE=check; BASE=$HOME/.ha-twin/baseline.json
case "${1:-}" in --baseline) BASE=${2:?baseline file};; --baseline-only) MODE=baseline;; esac
. "$HOME/.ha-twin/admin.env"
fail=0
if [ "$MODE" = baseline ]; then
  SEEDID=$(seed_id)
  if [ -f "$BASE" ] && [ "$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("seed_loaded"))' "$BASE" 2>/dev/null)" = "$SEEDID" ]; then
    echo "baseline is current for seed generation $SEEDID"; exit 0; fi
  echo "new seed generation ($SEEDID) since the baseline: retaking it on the clean twin"; rm -f "$BASE"
fi
echo "== T1 check_config"
out=$(kubectl -n ha-twin exec deploy/ha-twin -- python3 -m homeassistant --script check_config -c /config 2>&1); rc=$?
out=$(printf '%s' "$out" | sed 's/\x1b\[[0-9;]*m//g')
# The exit code decides (Argus V3); the text scan stays as a second net.
if [ "$rc" -ne 0 ] || echo "$out" | grep -q -E "^(ERROR|Failed config)|Invalid config"; then echo "check_config rc=$rc"; echo "$out" | tail -8 | cut -c1-200; fail=1; else echo pass; fi
echo "== T2 RUNNING, T4 static sweeps, T5 template health, T6 scenarios"
# Credentials go over stdin (printf is a builtin): never in an argv, so never in ps (Argus V3). Line 3 = T6 scenarios.
SC=$(python3 - "$HERE/scenarios" <<'PY'
import glob, json, sys
print(json.dumps([json.load(open(f)) for f in sorted(glob.glob(sys.argv[1] + "/*.json"))]))
PY
)
RES=$(mktemp); trap 'rm -f "$RES"' EXIT
printf '%s\n%s\n%s\n' "$TWIN_USER" "$TWIN_PASS" "$SC" | kubectl -n ha-twin exec -i deploy/ha-twin -- python3 -c "$(cat "$HERE/twin-check.py")" 2>&1 | tail -1 > "$RES"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(json.dumps({k:(v if not isinstance(v,list) else len(v)) for k,v in d.items() if k!="t6"}))' "$RES" 2>/dev/null || { echo "no JSON from the twin pod"; head -c 300 "$RES"; echo; fail=1; }
grep -q '"state": "RUNNING"' "$RES" || fail=1
echo "== T3-lite unavailable vs baseline"
n=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["unavailable_or_unknown"])' "$RES" 2>/dev/null || echo -1)
if [ -f "$BASE" ]; then b=$(python3 -c 'import json;print(json.load(open("'"$BASE"'"))["unavailable_or_unknown"])'); echo "now=$n baseline=$b"; [ "$n" -le "$b" ] || fail=1
  ne=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["entities"])' "$RES" 2>/dev/null || echo 0); be=$(python3 -c "import json;print(json.load(open(\"$BASE\"))[\"entities\"])"); echo "entities now=$ne baseline=$be"; [ "$ne" -ge "$be" ] || fail=1
else cp "$RES" "$BASE"; echo "baseline written ($n)"; fi
echo "== T4 to T7 verdict (new findings against the baseline)"
if [ -s "$RES" ]; then python3 "$HERE/twin-eval.py" "$RES" "$BASE" || fail=1; else fail=1; fi
if [ "$MODE" = baseline ] && [ $fail -eq 0 ]; then
  python3 -c 'import json,sys;p=sys.argv[1];d=json.load(open(p));d["seed_loaded"]=sys.argv[2];json.dump(d,open(p,"w"))' "$BASE" "$SEEDID"; fi
[ $fail -eq 0 ] && echo "TWIN PASS" || echo "TWIN FAIL"
exit $fail
