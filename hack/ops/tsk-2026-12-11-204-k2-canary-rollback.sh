#!/usr/bin/env bash
# tsk-2026-12-11-204 K2 (Argus C3b): canary with automatic rollback.
# Usage: tsk-2026-12-11-204-k2-canary-rollback.sh <k2-commit-sha-on-main> <git-worktree-for-revert>
# 1. waits until Flux has applied <sha> (or a descendant) to web, network-policies and teamtest-hermes;
# 2. runs the K2 canary; exit 0 -> GREEN, done;
# 3. on ANY failure (canary red, Flux not ready, timeout): git revert <sha> on origin/main, push to main,
#    flux reconcile source + the three Kustomizations, then re-run the ADULT checks only. Exit 1.
# No rm anywhere; read-only probes; no secrets printed.
set -uo pipefail
SHA="${1:?k2 commit sha}"; WT="${2:?worktree path}"
HERE="$(cd "$(dirname "$0")" && pwd)"
KS=(family-ai-network-policies family-ai-web family-ai-teamtest-hermes)
NS=family-ai
export K2_SINCE; K2_SINCE="$(date -u +%Y-%m-%dT%H:%M:%S)"

reconcile_all() {
  flux -n flux-system reconcile source git flux-system --timeout=3m || return 1
  for k in "${KS[@]}"; do flux -n flux-system reconcile ks "$k" --timeout=5m || return 1; done
}
applied() { # all three ks Ready and lastAppliedRevision contains $1 as ancestor
  for k in "${KS[@]}"; do
    rev=$(kubectl -n flux-system get ks "$k" -o jsonpath='{.status.lastAppliedRevision}'); rev="${rev##*sha1:}"
    rdy=$(kubectl -n flux-system get ks "$k" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')
    [ "$rdy" = True ] && git -C "$WT" merge-base --is-ancestor "$1" "$rev" 2>/dev/null || return 1
  done
}
rollouts() {
  kubectl -n "$NS" rollout status deploy/egress-proxy --timeout=180s &&
  kubectl -n "$NS" rollout status deploy/web-extract --timeout=180s &&
  kubectl -n "$NS" rollout status deploy/hermes-profiel-test-kind --timeout=300s
}
adult_checks() { # same probes as the canary, adults only
  local f=0 got
  for spec in "3131 https://example.com/ 200" "3135 https://example.com/ 200" "3135 http://172.16.2.1/ 403"; do
    set -- $spec
    got=$(kubectl -n "$NS" exec deploy/web-extract -- env PYTHONDONTWRITEBYTECODE=1 python -c '
import sys, urllib.request, urllib.error
p = "http://egress-proxy.family-ai.svc.cluster.local:" + sys.argv[1]
o = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p}))
try:
    print(o.open(urllib.request.Request(sys.argv[2], headers={"User-Agent": "k2-canary"}), timeout=20).status)
except urllib.error.HTTPError as e:
    print(e.code)
except OSError as e:
    print("403" if "403" in str(e) else "ERR")
' "$1" "$2")
    [ "$got" = "$3" ] && echo "PASS adult squid $1 $2 -> $got" || { echo "FAIL adult squid $1 $2 -> $got"; f=1; }
  done
  for d in hermes-profiel-test hermes-profiel-1 hermes-profiel-4; do
    got=$(kubectl -n "$NS" exec "deploy/$d" -c app -- env PYTHONDONTWRITEBYTECODE=1 python3 -c '
import urllib.request, urllib.error
o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    print(o.open("http://web-extract.family-ai.svc.cluster.local:8080/health", timeout=20).status)
except urllib.error.HTTPError as e:
    print(e.code)
except OSError:
    print("ERR")
')
    [ "$got" = 200 ] && echo "PASS adult $d -> web-extract /health $got" || { echo "FAIL adult $d -> web-extract /health $got"; f=1; }
  done
  return $f
}
rollback() {
  echo "K2 ROLLBACK: $1"
  git -C "$WT" fetch -q origin && git -C "$WT" checkout -q --detach origin/main &&
  git -C "$WT" revert --no-edit "$SHA" &&
  git -C "$WT" push -q origin HEAD:refs/heads/main || { echo "K2 ROLLBACK PUSH FAILED - manual action"; exit 2; }
  RSHA=$(git -C "$WT" rev-parse HEAD); echo "reverted as $RSHA"
  for i in 1 2 3 4 5 6 7 8 9 10; do reconcile_all; applied "$RSHA" && break; sleep 30; done
  applied "$RSHA" || { echo "K2 ROLLBACK NOT APPLIED - manual action"; exit 2; }
  rollouts
  adult_checks && echo "K2 ROLLED BACK, adults GREEN" || echo "K2 ROLLED BACK, adults RED - manual action"
  exit 1
}

ready=0
for i in 1 2 3 4 5 6 7 8 9 10; do reconcile_all; applied "$SHA" && { ready=1; break; }; sleep 30; done
[ "$ready" = 1 ] || rollback "Flux did not apply $SHA Ready"
rollouts || rollback "rollout not complete"
"$HERE/tsk-2026-12-11-204-k2-canary.sh" || rollback "canary red"
echo "K2 DEPLOYED, canary GREEN"
