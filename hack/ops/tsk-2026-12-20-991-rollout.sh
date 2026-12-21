#!/usr/bin/env bash
# tsk-2026-12-20-991 + tsk-2026-12-20-509: roll the `geheugen` plugin out, with the safety net off (AGR-044), in phases, with canary checks and auto-rollback. Run on the Mini.
#   hack/ops/tsk-2026-12-20-991-rollout.sh phase1|phase2|phase3 [--dry-run]
#   phase1  hermes-profiel-test, hermes-profiel-test-kind   (+ functional probe, test data only)
#   phase2  hermes-profiel-4 canary                         (+ functional probe, test data only)
#   phase3  hermes-profiel-1, -2, -3                        (health only: no chat is opened, no child content is read)
# One phase = one merge commit on main (the phase commit of branch mack/tsk-509-vangnet-uit), pushed through
# gh-app-push.sh; Flux follows `deploy`, which the promote workflow moves (pushed by hand when it lags). A failed check =
# `git revert -m 1` of that merge, pushed, reconciled and read back; exit 1. Prints counts, names and codes only.
set -uo pipefail
PHASE="${1:?phase1|phase2|phase3}"; DRY="${2:-}"
export PATH=$HOME/.local/share/mise/shims:$HOME/bin:/opt/homebrew/bin:/usr/bin:/bin:$PATH
BRANCH=mack/tsk-509-vangnet-uit   # tsk-991 geheugen plugin + tsk-509 vangnet uit (AGR-044), one canary per phase
MAIN=$HOME/Code/homelab-migration/vdhinfra
W=$HOME/.team-work/2026-12-20-tsk991/rollout-wt
OPS=$HOME/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh
cd "$MAIN" || exit 2   # mise shims (kubectl, flux, sops) resolve their versions from this repo's .mise.toml
# phase commits of the branch, oldest first: [plugin+tooling] [phase1] [phase2] [phase3]
# (found by subject; phase 3 merges the branch tip, so later fix commits on the branch land with it)
COMMIT_P1=${COMMIT_P1:-$(git -C "$MAIN" log "$BRANCH" --format=%H --grep='vangnet uit in the two team test profiles' -1)}
COMMIT_P2=${COMMIT_P2:-$(git -C "$MAIN" log "$BRANCH" --format=%H --grep='vangnet uit in profiel-4 canary' -1)}
COMMIT_P3=${COMMIT_P3:-$(git -C "$MAIN" rev-parse "$BRANCH")}
STATE=$HOME/.team-work/2026-12-20-tsk991
case "$PHASE" in
  phase1) COMMIT=$COMMIT_P1; PROFILES="test test-kind"; KS=family-ai-teamtest-hermes; PROBE=1;;
  phase2) COMMIT=$COMMIT_P2; PROFILES="4";              KS=family-ai-hermes;          PROBE=1;;
  phase3) COMMIT=$COMMIT_P3; PROFILES="1 2 3";          KS=family-ai-hermes;          PROBE=0;;
  *) echo "usage: $0 phase1|phase2|phase3 [--dry-run]"; exit 2;;
esac
NS=family-ai
say(){ echo "[$(date +%H:%M:%S)] $*"; }
fail(){ say "FAIL: $*"; rollback; exit 1; }
MERGE=""

preflight() {
  # window guard: Talos windows 01:00-08:00 on 21-12 and 22-12, the open-search rollout around 08:47 on 21-12
  local hm; hm=$(date +%H%M); local d; d=$(date +%F)
  if [ "$d" = 2026-12-21 ] || [ "$d" = 2026-12-22 ]; then
    [ "$hm" -ge 0100 ] && [ "$hm" -lt 0800 ] && { say "refuse: inside the Talos window"; exit 3; }
  fi
  [ "$d" = 2026-12-21 ] && [ "$hm" -ge 0800 ] && [ "$hm" -lt 1000 ] && { say "refuse: around the 08:47 open-search rollout (not before 10:00)"; exit 3; }
  [ "$d" = 2026-12-22 ] && { say "refuse: 22-12 is the photo-path day"; exit 3; }
  local fr; fr=$("$OPS" freeze status 2>&1 | grep -v "mise WARN" | head -1); say "freeze: $fr"
  case "$fr" in *"no active freezes"*) ;; *) say "refuse: freeze active"; exit 3;; esac
  for ks in family-ai-hermes family-ai-teamtest-hermes; do
    kubectl -n flux-system get ks $ks -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null | grep -q True || { say "refuse: $ks not Ready"; exit 3; }
  done
  for p in $PROFILES; do kubectl -n $NS get deploy hermes-profiel-$p -o jsonpath='{.status.readyReplicas}' | grep -q 1 || { say "refuse: hermes-profiel-$p not ready"; exit 3; }; done
  # Argus F8: the family profiles follow only after the canary has run as a real canary
  if [ "$PHASE" = phase3 ]; then
    [ -f "$STATE/phase2-ok.epoch" ] || { say "refuse: phase2 (canary profiel-4) has not passed"; exit 3; }
    [ $(( $(date +%s) - $(cat "$STATE/phase2-ok.epoch") )) -ge 3600 ] || { say "refuse: the canary has run less than 60 minutes"; exit 3; }
  fi
  if [ "$PHASE" = phase2 ]; then
    [ -f "$STATE/phase1-ok.epoch" ] || { say "refuse: phase1 (test profiles) has not passed"; exit 3; }
  fi
  say "preflight ok ($PHASE: $PROFILES)"
}

wait_roll() {
  for p in $PROFILES; do
    kubectl -n $NS rollout status deploy/hermes-profiel-$p --timeout=420s >/dev/null 2>&1 || return 1
  done
}

plugin_present() { # $1 profile, $2 want present|absent; compares the sha of plugins/geheugen/__init__.py with the repo
  local want="$2" got
  got=$(kubectl -n $NS exec deploy/hermes-profiel-$1 -c app -- sh -c 'sha256sum /opt/data/plugins/geheugen/__init__.py 2>/dev/null | cut -c1-64' 2>/dev/null)
  if [ "$want" = present ]; then
    local exp; exp=$(git -C "$W" show "$COMMIT:hack/family-ai/plugins/geheugen/__init__.py" | shasum -a 256 | cut -c1-64)
    [ "$got" = "$exp" ]
  else [ -z "$got" ]; fi
}

vangnet_off() { # $1 profile: AGR-044 read-back in the pod: gezin plugin and toolset gone, webeerlijk answer filter off where webeerlijk runs
  kubectl -n $NS exec deploy/hermes-profiel-$1 -c app -- sh -c '
    if grep -q "\"gezin\"" /opt/data/config.yaml; then exit 1; fi
    if grep -q "\"webeerlijk\"" /opt/data/config.yaml; then
      grep -q "\"filter\": false" /opt/data/plugins/webeerlijk/instellingen.json || exit 2
      grep -q "_instellingen().get(\"filter\") is not False" /opt/data/plugins/webeerlijk/__init__.py || exit 3
    fi' >/dev/null 2>&1
}

errors_in_log() { # counts of geheugen tracebacks / failures in the pod logs since start
  kubectl -n $NS logs deploy/hermes-profiel-$1 -c app --since=10m 2>/dev/null | grep -c -i -E "geheugen.*(failed|traceback)|Traceback.*geheugen" || true
}

probe() { # $1 profile (test profiles only)
  local p="$1" key port=18741
  key=$(kubectl -n $NS exec deploy/hermes-profiel-$p -c app -- sh -c 'printf %s "$API_SERVER_KEY"' 2>/dev/null)
  [ -n "$key" ] || { say "probe: no key for $p"; return 1; }
  kubectl -n $NS port-forward deploy/hermes-profiel-$p $port:8642 >/dev/null 2>&1 & local pf=$!
  sleep 4
  PROBE_KEY="$key" PROBE_CAT="kubectl -n $NS exec deploy/hermes-profiel-$p -c app -- cat /opt/data/memories/USER.md" \
    python3 -I "$W/hack/family-ai/geheugen_probe.py" "http://127.0.0.1:$port"
  local rc=$?; kill $pf 2>/dev/null; return $rc
}

rollback() {
  [ -n "$MERGE" ] || { say "nothing merged yet, nothing to roll back"; return; }
  say "AUTO-ROLLBACK of $MERGE"
  git -C "$W" fetch -q origin main && git -C "$W" checkout -q --detach origin/main
  git -C "$W" revert -m 1 --no-edit "$MERGE" >/dev/null && "$MAIN/hack/ops/gh-app-push.sh" "$W" push origin HEAD:refs/heads/main
  "$MAIN/hack/ops/gh-app-push.sh" "$W" push origin HEAD:refs/heads/deploy
  flux reconcile source git flux-system -n flux-system >/dev/null 2>&1; flux reconcile ks $KS -n flux-system >/dev/null 2>&1
  wait_roll && for p in $PROFILES; do plugin_present $p absent && say "read-back $p: plugin absent" || say "read-back $p: PLUGIN STILL PRESENT"; done
}

preflight
say "== $PHASE merge of $COMMIT"
prepare_merge() {
  git -C "$MAIN" fetch -q origin
  git -C "$MAIN" worktree remove --force "$W" 2>/dev/null; rm -rf "$W"
  git -C "$MAIN" worktree add -q --detach "$W" origin/main || return 1
  git -C "$W" merge --no-ff -q -m "Merge geheugen plugin and vangnet uit $PHASE (tsk-2026-12-20-991, tsk-2026-12-20-509)" "$COMMIT" || { git -C "$W" merge --abort 2>/dev/null; return 1; }
}
prepare_merge || { say "merge failed"; exit 2; }
git -C "$W" diff --stat origin/main HEAD | tail -1
if [ "$DRY" = "--dry-run" ]; then say "dry run: stop before the push (merge $(git -C "$W" rev-parse HEAD) stays local)"; exit 0; fi
"$OPS" change new family-ai-hermes low --actor infra-ops --summary "geheugen plugin and vangnet uit (AGR-044) $PHASE ($PROFILES), tsk-2026-12-20-991 and tsk-2026-12-20-509" 2>&1 | grep -v "mise WARN" | tail -1
pushed=0
for try in 1 2 3; do
  if "$MAIN/hack/ops/gh-app-push.sh" "$W" push origin HEAD:refs/heads/main >/dev/null 2>&1; then pushed=1; break; fi
  say "push of main rejected (main moved), merging again ($try)"; prepare_merge || { say "re-merge failed"; exit 2; }
done
[ "$pushed" = 1 ] || { say "FAIL: could not push main"; exit 2; }
MERGE=$(git -C "$W" rev-parse HEAD)
deploy_has_merge() { git -C "$W" fetch -q origin deploy 2>/dev/null && git -C "$W" merge-base --is-ancestor "$MERGE" FETCH_HEAD; }
for i in $(seq 1 24); do deploy_has_merge && break; sleep 10; done
deploy_has_merge || { say "deploy lags, pushing by hand"; "$MAIN/hack/ops/gh-app-push.sh" "$W" push origin "$MERGE:refs/heads/deploy" >/dev/null 2>&1; deploy_has_merge || fail "deploy does not hold the merge"; }
flux reconcile source git flux-system -n flux-system >/dev/null 2>&1; flux reconcile ks $KS -n flux-system >/dev/null 2>&1
sleep 20
wait_roll || fail "rollout did not finish in 7 minutes"
for p in $PROFILES; do
  plugin_present $p present || fail "hermes-profiel-$p: plugin file missing or different"
  vangnet_off $p || fail "hermes-profiel-$p: vangnet (gezin plugin or webeerlijk answer filter) is not off in the pod"
  n=$(errors_in_log $p); [ "${n:-0}" = 0 ] || fail "hermes-profiel-$p: $n geheugen error lines"
  say "profiel-$p: pod ready, plugin present, geheugen errors 0, vangnet off, restarts $(kubectl -n $NS get pod -l app.kubernetes.io/instance=hermes-profiel-$p -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}' 2>/dev/null)"
done
if [ "$PROBE" = 1 ]; then
  for p in $PROFILES; do
    say "probe on profiel-$p"; probe $p || fail "functional probe on profiel-$p"
    # the guard must have seen replies on this provider path (the plugin logs once at the 1st, 10th, 100th reply)
    kubectl -n $NS logs deploy/hermes-profiel-$p -c app --since=30m 2>/dev/null | grep -q "geheugen: reply checking active" || fail "profiel-$p: honesty guard saw no reply (unknown response shape?)"
    say "profiel-$p: honesty guard active"
  done
fi
sleep 120
for p in $PROFILES; do kubectl -n $NS get deploy hermes-profiel-$p -o jsonpath='{.status.readyReplicas}' | grep -q 1 || fail "profiel-$p not ready after the soak"; done
case "$PHASE" in phase1) date +%s > "$STATE/phase1-ok.epoch";; phase2) date +%s > "$STATE/phase2-ok.epoch";; esac
say "$PHASE OK (merge $MERGE)"
