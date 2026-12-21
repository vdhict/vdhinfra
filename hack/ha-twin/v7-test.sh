#!/usr/bin/env bash
# V7 (design validation plan): reintroduce the chg-2026-09-05-001 nested-condition defect as a test automation on the
# TWIN ONLY and prove that twin-check T4b and T6 fail, the live gate stays CLOSED, the fixed form passes, and the twin
# returns to its original automations.yaml. Live HA is only read (sha256sum, by twin-apply and live-gate).
# Usage: v7-test.sh           (Mini, kubectl from mise). Refuses 01:00-08:00 Europe/Amsterdam (Talos window).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/gate-lib.sh"
H=$(TZ=Europe/Amsterdam date +%H); H=$((10#$H))
if [ "$H" -ge 1 ] && [ "$H" -lt 8 ] && [ "${V7_IGNORE_WINDOW:-}" != yes ]; then echo "refused: cluster frozen 01:00-08:00 (Talos work)"; exit 2; fi
res=0
W=$HOME/.ha-twin/work; mkdir -p "$W"; chmod 700 "$W"
ORIG=$W/v7-orig-automations.yaml
kubectl -n ha-twin exec deploy/ha-twin -- cat /config/automations.yaml > "$ORIG" || { echo "cannot read twin automations.yaml"; exit 2; }
python3 -c 'import sys;sys.exit(0 if open(sys.argv[1]).read().strip() else 1)' "$ORIG" || { echo "twin automations.yaml empty: refused"; exit 2; }
if grep -q v7_nested_condition_test "$ORIG"; then echo "twin already holds the V7 automation: restoring first"; python3 - "$ORIG" <<'PY'
import re, sys
p = sys.argv[1]; t = open(p).read()
i = t.find("\n# V7 ")
open(p, "w").write(t[:i + 1] if i >= 0 else t)
PY
fi
sha() { sha256sum "$1" | cut -d' ' -f1; }
cat "$ORIG" "$HERE/v7/buggy.yaml" > "$W/v7-buggy.yaml"; cat "$ORIG" "$HERE/v7/fixed.yaml" > "$W/v7-fixed.yaml"
# The restored twin keeps a registry leftover of the test automation (state unavailable, restored): the first twin-apply
# may therefore end TWIN FAIL (T4a). twin-cleanup.py removes it (and the two mock states), then twin-check must PASS.
cleanup() { . "$HOME/.ha-twin/admin.env"
  printf '%s\n%s\nautomation.v7_nested_condition_test\nstate:sensor.v7_return\nstate:sensor.v7_lamp\n' "$TWIN_USER" "$TWIN_PASS" \
    | kubectl -n ha-twin exec -i deploy/ha-twin -- python3 -c "$(cat "$HERE/twin-cleanup.py")" 2>&1 | tail -4; }
restore() { bash "$HERE/twin-apply.sh" automations.yaml "$ORIG" >"$W/v7-restore.log" 2>&1; echo "restore apply rc=$? ($(tail -1 "$W/v7-restore.log"))"
  cleanup
  bash "$HERE/twin-check.sh" >"$W/v7-final.log" 2>&1; frc=$?; echo "final twin-check rc=$frc ($(tail -1 "$W/v7-final.log"))"; [ "$frc" = 0 ] || res=1
  rm -f "$HOME/.ha-twin/pass/$(sha "$ORIG").json" "$HOME/.ha-twin/pass/$(sha "$W/v7-fixed.yaml").json" "$HOME/.ha-twin/pass/$(sha "$W/v7-buggy.yaml").json"; }
trap restore EXIT
echo "== 1 buggy automation on the twin: twin-apply must FAIL"
bash "$HERE/twin-apply.sh" automations.yaml "$W/v7-buggy.yaml" >"$W/v7-buggy.log" 2>&1; rc=$?
tail -3 "$W/v7-buggy.log"; echo "twin-apply rc=$rc (expected 1)"; [ "$rc" = 1 ] || res=1
echo "== 2 twin-check on the buggy twin: T4b and T6 must FAIL"
bash "$HERE/twin-check.sh" >"$W/v7-check.log" 2>&1; crc=$?
grep -E "^(FAIL|ok  ) (T4b|T6)|^TWIN " "$W/v7-check.log"; echo "twin-check rc=$crc (expected 1)"
[ "$crc" = 1 ] || res=1
grep -q "^FAIL T4b" "$W/v7-check.log" || { echo "T4b did not fail"; res=1; }
grep -q "^FAIL T6" "$W/v7-check.log" || { echo "T6 did not fail"; res=1; }
echo "== 3 live gate for the buggy file must stay CLOSED"
bash "$HERE/live-gate.sh" automations.yaml "$W/v7-buggy.yaml"; grc=$?; echo "live-gate rc=$grc (expected 1)"; [ "$grc" = 1 ] || res=1
ls "$HOME/.ha-twin/pass/$(sha "$W/v7-buggy.yaml").json" >/dev/null 2>&1 && { echo "unexpected stamp for the buggy file"; res=1; }
echo "== 4 fixed form (if -> stop) must PASS"
bash "$HERE/twin-apply.sh" automations.yaml "$W/v7-fixed.yaml" >"$W/v7-fixed.log" 2>&1; frc=$?
tail -2 "$W/v7-fixed.log"; echo "twin-apply rc=$frc (expected 0)"; [ "$frc" = 0 ] || res=1
bash "$HERE/twin-check.sh" 2>&1 | grep -E "^(FAIL|ok  ) (T4b|T6)|^TWIN "
echo "== 5 restore the original automations.yaml (trap)"
trap - EXIT; restore
[ "$res" = 0 ] && echo "V7 PASS" || echo "V7 FAIL"
exit $res
