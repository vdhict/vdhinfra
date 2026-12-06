#!/usr/bin/env bash
# Offline tests for chg-2026-11-24-003-e09-c4-readback.py (Argus e09-r2 C4 d: one test on a fixture row, pass+chooseWay -> not clean).
# Fixtures go to a mktemp dir; nothing is deleted (AGR-121). A random sentinel sits in notes/reason/title/selfCheck of every
# fixture; it must never reach the script's output.
set -uo pipefail
H="$(cd "$(dirname "$0")" && pwd)"
V="$H/chg-2026-11-24-003-e09-c4-readback.py"
D=$(mktemp -d "${TMPDIR:-/tmp}/e09-c4-test.XXXXXX")
SENT="SENTINEL-$(openssl rand -hex 12)"
export SENT D
RID="2026-12-05T00-20-00-000Z-dev-tenant"

mk() { # mk <name> <python expression body editing dict r>; writes $D/<name>.json
  python3 -I - "$D/$1.json" "$2" <<'PY'
import json, os, sys
s = os.environ["SENT"]
r = {"runId": "2026-12-05T00-20-00-000Z-dev-tenant", "target": "dev-tenant", "set": "nightly", "commit": "c3b9b596e467d235ab4082b9c82cf076523b5c30",
     "startedAt": "2026-12-05T00:20:00.000Z", "finishedAt": "2026-12-05T01:45:00.000Z", "selfCheck": {"tid": s, "roles": [s]},
     "cases": [{"id": "E01", "title": s, "items": [s], "status": "pass"},
               {"id": "E09", "title": s, "items": [s], "status": "pass", "checks": [{"name": s, "ok": True}], "screenshots": [s]}],
     "personaStateDiff": [], "artefactScan": {"files": 3, "tapsSeen": 0, "hits": []}}
e9 = r["cases"][1]
exec(sys.argv[2])
open(sys.argv[1], "w").write(json.dumps(r) if not isinstance(r, str) else r)
PY
}
log() { # log <name> <E09 status> [chooser]; writes $D/<name>.log in the e2e.log JSON-lines shape
  { echo '{"time":"2026-12-05T00:20:00.000Z","msg":"testing","commit":"c3b9b596e467d235ab4082b9c82cf076523b5c30"}'
    echo "plain text line with $SENT"
    echo '{"time":"2026-12-05T00:30:00.000Z","msg":"case done","id":"E01","status":"pass"}'
    if [ "${3:-}" = chooser ]; then
      echo "{\"time\":\"2026-12-05T00:40:00.000Z\",\"msg\":\"case done\",\"id\":\"E09\",\"status\":\"$2\",\"chooseWay\":[\"choose-a-way attempt 1/3 $SENT\"]}"
    elif [ "$2" != none ]; then
      echo "{\"time\":\"2026-12-05T00:40:00.000Z\",\"msg\":\"case done\",\"id\":\"E09\",\"status\":\"$2\"}"
    fi; } > "$D/$1.log"
}

mk clean            'pass'
mk chooser          'e9["chooseWay"] = True; e9["notes"] = ["choose-a-way attempt 1/3 " + s]'
mk fail             'e9["status"] = "fail"; e9["reason"] = "reason " + s'
mk notrun           'e9["status"] = "not-run"'
mk weirdstatus      'e9["status"] = s'
mk noe09            'r["cases"] = [r["cases"][0]]'
mk twoe09           'r["cases"].append(dict(e9))'
mk nocases          'del r["cases"]'
mk wrongrid         'r["runId"] = "other-run"'
mk mock             'r["target"] = "mock"'
mk unfinished       'r["finishedAt"] = ""'
mk scanhit          'r["artefactScan"]["hits"] = ["hit " + s]'
mk noscan           'del r["artefactScan"]'
mk notjson          'r = "{not json " + s'
mk array            'r = "[1, 2, 3]"'
log clean-log pass
log chooser-log pass chooser
log fail-log fail
log none-log none

pass=0; wrong=0; n=0
t() { # name want_rc must_have_line args...
  local name=$1 want=$2 have=$3; shift 3; n=$((n+1))
  local out="$D/out-$n" rc r=ok why=""
  python3 -I "$V" "$@" > "$out" 2>&1; rc=$?
  [ "$rc" = "$want" ] || { r=WRONG; why="rc $rc"; }
  grep -qF -- "$have" "$out" || { r=WRONG; why="$why; missing '$have'"; }
  if grep -qF -- "$SENT" "$out"; then r=WRONG; why="$why; SENTINEL IN OUTPUT"; fi
  [ $r = ok ] && pass=$((pass+1)) || wrong=$((wrong+1))
  printf '%-5s %-58s want rc=%s got rc=%s %s\n' "$r" "$name" "$want" "$rc" "$why"
}

t "pass, no chooseWay -> CLEAN"                           0 "E09 C4 VERDICT: CLEAN"                 "$D/clean.json" --run-id "$RID"
t "pass + chooseWay (C4 d fixture row) -> NOT CLEAN"     1 "NOT CLEAN (pass, chooser)"             "$D/chooser.json" --run-id "$RID"
t "report.json missing -> NOT CLEAN"                     1 "NOT CLEAN (report.json missing)"       "$D/absent.json" --run-id "$RID"
t "report.json not JSON -> NOT CLEAN"                    1 "NOT CLEAN (report.json not JSON)"      "$D/notjson.json" --run-id "$RID"
t "report.json a JSON array -> NOT CLEAN"                1 "NOT CLEAN (report.json not an object)" "$D/array.json" --run-id "$RID"
t "E09 row missing -> NOT CLEAN"                         1 "NOT CLEAN (E09 row missing)"           "$D/noe09.json" --run-id "$RID"
t "two E09 rows -> NOT CLEAN"                            1 "NOT CLEAN (E09 row not unique)"        "$D/twoe09.json" --run-id "$RID"
t "cases missing -> NOT CLEAN"                           1 "NOT CLEAN (cases missing)"             "$D/nocases.json" --run-id "$RID"
t "E09 fail -> NOT CLEAN"                                1 "NOT CLEAN (E09 fail)"                  "$D/fail.json" --run-id "$RID"
t "E09 not-run -> NOT CLEAN"                             1 "NOT CLEAN (E09 not-run)"               "$D/notrun.json" --run-id "$RID"
t "E09 unknown status word -> NOT CLEAN, not echoed"     1 "NOT CLEAN (E09 <unknown>)"             "$D/weirdstatus.json" --run-id "$RID"
t "runId mismatch -> NOT CLEAN"                          1 "NOT CLEAN (runId mismatch)"            "$D/wrongrid.json" --run-id "$RID"
t "target mock -> NOT CLEAN"                             1 "NOT CLEAN (target is not dev-tenant)"  "$D/mock.json" --run-id "$RID"
t "finishedAt empty -> NOT CLEAN"                        1 "NOT CLEAN (run did not finish)"        "$D/unfinished.json" --run-id "$RID"
t "artefactScan hit -> NOT CLEAN"                        1 "NOT CLEAN (artefactScan hits)"         "$D/scanhit.json" --run-id "$RID"
t "artefactScan missing -> NOT CLEAN"                    1 "NOT CLEAN (artefactScan missing)"      "$D/noscan.json" --run-id "$RID"
t "clean report + clean log -> CLEAN"                    0 "E09 C4 VERDICT: CLEAN"                 "$D/clean.json" --run-id "$RID" --e2e-log "$D/clean-log.log"
t "clean report + log chooseWay key -> NOT CLEAN"        1 "NOT CLEAN (pass, chooser)"             "$D/clean.json" --run-id "$RID" --e2e-log "$D/chooser-log.log"
t "log without E09 case-done -> NOT CLEAN"               1 "NOT CLEAN (e2e.log E09 case-done line missing)" "$D/clean.json" --run-id "$RID" --e2e-log "$D/none-log.log"
t "log status differs from report -> NOT CLEAN"          1 "NOT CLEAN (e2e.log and report.json disagree on E09 status)" "$D/clean.json" --run-id "$RID" --e2e-log "$D/fail-log.log"
t "log path missing -> NOT CLEAN"                        1 "NOT CLEAN (e2e.log missing or unreadable)" "$D/clean.json" --run-id "$RID" --e2e-log "$D/absent.log"
t "no --run-id -> usage, rc 2"                           2 "Usage:"                                "$D/clean.json"

echo "RESULT: $pass ok, $wrong wrong (fixtures in $D)"
[ "$wrong" -eq 0 ]
