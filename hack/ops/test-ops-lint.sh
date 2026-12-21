#!/bin/bash
# wq-201 tests: ops change/incident writes refuse client and non-owner family terms. Works on a temp COPY of the ops tool
# and logs, never the real ones. Never prints a real term. Usage: hack/ops/test-ops-lint.sh
set -u
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../.." && pwd)
FILTER_DIR="$HOME/Code/pka-wires/chase/bin"
FAMILY_REAL="$HOME/.config/family-ai-eval/prompt-termen.txt"
[ -f "$FAMILY_REAL" ] && [ -f "$FILTER_DIR/client_filter.py" ] || { echo "STOP: real lists or client_filter missing"; exit 1; }
T=$(mktemp -d "${TMPDIR:-/tmp}/ops-lint-test.XXXXXX")
trap 'mv "$T" "$T.done" 2>/dev/null' EXIT
pass=0; fail=0
mkdir -p "$T/terms" "$T/ops" "$T/hack/git-hooks"
python3 -I - "$FILTER_DIR" "$T/terms" <<'PY' || { echo "STOP: cannot build synthetic term list"; exit 1; }
import sys
sys.path.insert(0, sys.argv[1])
from client_filter import new_key, digest, term_digests, render
d = sys.argv[2]; k = new_key(); key = bytes.fromhex(k)
ds = term_digests(["zqxsyntheticco"], key, org=True) | {digest(["zqxsentinel"], key)}
open(d + "/hmac-key", "w").write(k + "\n")
open(d + "/sentinel", "w").write(digest(["zqxsentinel"], key) + "\n")
open(d + "/client-terms.sha256", "w").write(render(ds))
PY
FAM=$(python3 -I - "$FAMILY_REAL" "$repo/hack/git-hooks/owner-allow.txt" <<'PY'
import sys, re
own = {l.strip().lower() for l in open(sys.argv[2]) if l.strip() and not l.startswith("#")}
for l in open(sys.argv[1]):
    t = l.strip()
    if t and not t.startswith("#") and re.fullmatch(r"[A-Za-z]+", t) and t.lower() not in own:
        print(t); break
PY
)
OWN=$(grep -v '^#' "$repo/hack/git-hooks/owner-allow.txt" | head -1)
[ -n "$FAM" ] && [ -n "$OWN" ] || { echo "STOP: no family term / owner token"; exit 1; }
cp "$repo/ops/ops" "$T/ops/ops"; cp "$repo/hack/git-hooks/owner-allow.txt" "$repo/hack/git-hooks/term-allow.txt" "$T/hack/git-hooks/"
cp "$repo/ops/freeze.yaml" "$repo/ops/privacy_redact.py" "$T/ops/" 2>/dev/null
cp "$here/fixtures/ops-cmdb.yaml" "$T/ops/cmdb.yaml"
mkdir -p "$T/ops/locks"
# existing-log fixture: made-up lines, never the live log
cat >"$T/ops/changes.jsonl" <<'LOG'
{"actor":"k8s-engineer","chg":"chg-2026-01-01-001","event":"requested","payload":{"reason":"seed","resource":"app.test","risk":"low","summary":"seed"},"ts":"2026-01-01T00:00:00Z"}
{"actor":"k8s-engineer","chg":"chg-2026-01-01-001","event":"planned","payload":{"n":{"a":["x"]}},"ts":"2026-01-01T00:01:00Z"}
LOG
cat >"$T/ops/incidents.jsonl" <<'LOG'
{"actor":"k8s-engineer","event":"opened","inc":"inc-2026-01-01-001","payload":{"severity":"sev3","summary":"seed"},"ts":"2026-01-01T00:00:00Z"}
LOG
OPS="$T/ops/ops"
run() { env OPS_LINT_TEST=1 OPS_LINT_CLIENT_TERMS="${CT:-$T/terms/client-terms.sha256}" OPS_LINT_FAMILY_LIST="${FL:-$FAMILY_REAL}" \
  OPS_LINT_FILTER_DIR="$FILTER_DIR" python3 -I "$OPS" "$@" >"$T/out" 2>"$T/err"; }
check() { # name want_rc got_rc [pattern in err] [log unchanged flag]
  local ok=1; [ "$2" = "$3" ] || ok=0
  [ -z "${4:-}" ] || grep -q -- "$4" "$T/err" || ok=0
  if grep -qi -- "zqxsyntheticco\|$FAM" "$T/out" "$T/err"; then ok=0; echo "  LEAK in output"; fi
  if [ $ok = 1 ]; then pass=$((pass+1)); echo "PASS $1"; else fail=$((fail+1)); echo "FAIL $1 (rc=$3 want $2)"; fi
}
snap() { cp "$T/ops/changes.jsonl" "$T/c.snap"; cp "$T/ops/incidents.jsonl" "$T/i.snap"; }
same() { cmp -s "$T/ops/changes.jsonl" "$T/c.snap" && cmp -s "$T/ops/incidents.jsonl" "$T/i.snap"; }
A="--actor k8s-engineer"
CHG=$(grep -o '"chg":"chg-[0-9-]*"' "$T/ops/changes.jsonl" | tail -1 | cut -d'"' -f4)

run change new app.test low --actor k8s-engineer --summary "plain summary" --reason "plain"
check "clean change new accepted" 0 $?
run change event "$CHG" executed --actor k8s-engineer --payload-json '{"note":"fine","n":{"a":["x","y"]}}'
check "clean change event accepted" 0 $?
run change event "$CHG" executed --actor k8s-engineer --payload-json "{\"note\":\"fine $OWN\"}"
check "owner name accepted" 0 $?
run change list; check "existing changes.jsonl still parses (list)" 0 $?
if grep -q "warning: bad json" "$T/err"; then fail=$((fail+1)); echo "FAIL bad json warning"; else pass=$((pass+1)); echo "PASS no bad-json warning"; fi

snap
run change event "$CHG" executed --actor k8s-engineer --payload-json '{"a":{"b":["ok","see zqxsyntheticco here"]}}'
check "client term nested refused" 1 $? "REFUSED: field payload.a.b\[1\] (client)"
same && { pass=$((pass+1)); echo "PASS log unchanged after client refusal (byte compare)"; } || { fail=$((fail+1)); echo "FAIL log changed"; }
run change new app.test low --actor k8s-engineer --summary "about $FAM" --reason "r"
check "family term in summary refused" 1 $? "REFUSED: field payload.summary (family)"
same && { pass=$((pass+1)); echo "PASS log unchanged after family refusal"; } || { fail=$((fail+1)); echo "FAIL log changed"; }
run incident new sev3 --summary "x zqxsyntheticco"
check "incident new client refused" 1 $? "REFUSED: field payload.summary (client)"
run incident event inc-2026-01-01-001 mitigated --payload-json "{\"detail\":\"$FAM\"}"
check "incident event family refused" 1 $? "REFUSED: field payload.detail (family)"
same && { pass=$((pass+1)); echo "PASS incidents/changes unchanged"; } || { fail=$((fail+1)); echo "FAIL log changed"; }
CT="$T/terms/missing" run change new app.test low --actor k8s-engineer --summary clean
check "missing client list fails closed" 1 $? "fail closed"
FL="$T/terms/missing" run change new app.test low --actor k8s-engineer --summary clean
check "missing family list fails closed" 1 $? "fail closed"
same && { pass=$((pass+1)); echo "PASS log unchanged after fail-closed"; } || { fail=$((fail+1)); echo "FAIL log changed"; }
echo "pass=$pass fail=$fail"; [ $fail = 0 ]
