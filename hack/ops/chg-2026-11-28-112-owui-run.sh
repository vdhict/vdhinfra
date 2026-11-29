#!/usr/bin/env bash
# chg-2026-11-28-112: run hack/ops/chg-2026-11-28-112-owui-in-pod.py in the open-webui pod.
#   chg-2026-11-28-112-owui-run.sh <system-test.txt> <system-test-kind.txt> <evidence-file> <mode> [mode...]
#   modes: dry | apply | verify | rollback
# system-*.txt: the Open WebUI system prompt of each test model. chg-2026-11-28-114: pass an EMPTY file for both
# (Mack's bundle has no neutralised Open WebUI prompt; the family ones carry names, ev chg-112/02 C5). The persona is
# the Hermes SOUL from bin/test-prompts. The gateway keys are piped from the generated Secrets
# family-ai-teamtest-{v,k}-tokens; keys and prompt texts are never in argv, a repo file or output. Write-once evidence.
# SHOWCASE: group-permission overrides for the TEST groups only. The family groups owui-profiel-1..4 are never written.
#   automations: per-group effective today (global automations.enable is already true, every family group has false).
#   Web search, voice (STT) and the web loader are GLOBAL switches in Open WebUI and the family groups already carry
#   web_search/stt = true, so they cannot be turned on for the test groups alone without touching family config:
#   owner decision, not in this script.
set -uo pipefail
SYS_V="${1:?system prompt test}"; SYS_K="${2:?system prompt test-kind}"; EV="${3:?evidence}"; shift 3
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
# chg-2026-11-28-114: automations on the ADULT test group only (Argus showcase review, bundle 3: GO adult test group only).
SHOWCASE='{"owui-profiel-test": {"features": {"automations": true}}}'
key() {   # the gateway key of one test profile; rollback needs none, so a missing Secret is only fatal elsewhere
  if kubectl -n family-ai get secret "$1" >/dev/null 2>&1; then
    kubectl -n family-ai get secret "$1" -o jsonpath='{.data.API_SERVER_KEY}' | base64 -d
  else
    [ "$2" = rollback ] || { echo "STOP: Secret $1 missing (step 3a not done)" >&2; return 1; }
    printf '%048d' 0   # shape-valid placeholder, never used by rollback
  fi
  echo
}
RC=0
exec > >(tee "$EV") 2>&1
echo "chg-2026-11-28-112 OWUI records $(date -u +%FT%TZ)"
for MODE in "$@"; do
  echo "-- $MODE"
  { key family-ai-teamtest-v-tokens "$MODE" && key family-ai-teamtest-k-tokens "$MODE"; } \
  | SHOWCASE="$SHOWCASE" /usr/bin/python3 -I -c '
import hashlib, json, os, sys
kv, kk = sys.stdin.read().split()
sv, sk = open(sys.argv[1]).read(), open(sys.argv[2]).read()
P = lambda mid, naam, grp, tg, tm, url, key, s: {"model_id": mid, "naam": naam, "group": grp, "template_group": tg,
    "template_model": tm, "conn_url": url, "conn_key": key, "system": s, "system_sha256": hashlib.sha256(s.encode()).hexdigest()}
print(json.dumps({"fam": ["hermes-agent-profiel-1", "hermes-agent-profiel-2", "hermes-agent-profiel-3"],
  "profiles": [P("hermes-agent-profiel-test", "Testprofiel team", "owui-profiel-test", "owui-profiel-1", "hermes-agent-profiel-1",
                 "http://hermes-profiel-test:8642/v1", kv, sv),
               P("hermes-agent-profiel-test-kind", "Testprofiel kind", "owui-profiel-test-kind", "owui-profiel-3", "hermes-agent-profiel-3",
                 "http://hermes-profiel-test-kind:8642/v1", kk, sk)],
  "showcase": json.loads(os.environ["SHOWCASE"]), "functions": []}))' "$SYS_V" "$SYS_K" \
  | kubectl -n family-ai exec -i deploy/open-webui -c app -- python3 -I -B -c "$(cat "$HERE/chg-2026-11-28-112-owui-in-pod.py")" "$MODE"
  [ "${PIPESTATUS[2]}" -eq 0 ] || RC=1
done
echo "EXIT $RC"
exit "$RC"
