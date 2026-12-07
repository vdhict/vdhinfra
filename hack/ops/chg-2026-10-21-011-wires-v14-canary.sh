#!/usr/bin/env bash
# chg-2026-10-21-011 (tsk-2026-10-21-009, wq-371): post-pin canary + automatic rollback for cluster-wires v14-b943629.
# Run AFTER vdhinfra commit <pin-sha> (GitRepository cluster-wires -> 682f286) is on origin/main.
#   1. Flux: GitRepository flux-system/cluster-wires serves 682f286, Kustomization mypka/mypka-wires Ready on it.
#   2. Readback, hold-aware (r2, after the 07-12 rollback f801212f): a CronJob with annotation
#      kustomize.toolkit.fluxcd.io/reconcile=disabled is HELD (Flux does not touch it; 07-12: ortho) and must stay
#      @3bf1cee4; every NOT-held one must be @7319f00c. Held ones get v14 only when the hold is lifted (then Argus C2).
#   3. Argus C1: no env var DEBUG / DEBUGP / PKA_ORTHO_DEBUG_CONTENT (or *ORTHO_DEBUG*) in any mypka CronJob or Job.
#   4. One manual run per LIVE, NOT-held wire (suspend=false at run time; 07-12: school, tennis): Job from the CronJob,
#      Complete within 10 min, container exitCode 0. Exit codes only: pod logs are NOT read (family content).
#   Any failure -> rollback: git revert <pin-sha> on origin/main, push, reconcile, read back 3bf1cee4 on all 9.
# Argus C2 (mail-draft / daily-summary lines = 0 after ortho's first run) is NOT here: ortho stays suspended
# (hold until after 2026-12-11); it is an open check with a date on the change.
# Refuses 23:00-07:00 local (a wire run may notify; AGR-074). Nothing secret is printed.
# Usage: chg-2026-10-21-011-wires-v14-canary.sh <pin-sha> <evidence-file>
set -uo pipefail
PIN=${1:?pin sha}; EV=${2:?evidence file}
NEW=sha256:7319f00ccf614cd7bf55690367c014f369449a4c536807f7fdfac61b12866610
OLD=sha256:3bf1cee4e58b20df42c3da935ad3deea9e11518af3ad201fa389c92d452e280f
CW=682f2866dcf7515a76fce30df17f038e5049b0f2
REPO=$HOME/Code/homelab-migration/vdhinfra
TS=$(date -u +%Y%m%dT%H%M%SZ)
log() { echo "$*" | tee -a "$EV"; }
H=$(date +%H); if [ "$H" -ge 23 ] || [ "$H" -lt 7 ]; then echo "refusing: night silence (local hour $H)"; exit 2; fi
[ -e "$EV" ] && { echo "refusing: evidence file exists (write-once)"; exit 2; }
log "# wires v14 canary $TS pin $PIN (cluster-wires $CW, index ${NEW:7:8}, rollback ${OLD:7:8})"

images() {  # name suspend image-digest held per mypka CronJob on the wires image
  kubectl -n mypka get cronjob -o json | python3 -I -c 'import json,sys
for c in json.load(sys.stdin)["items"]:
  a = c["metadata"].get("annotations") or {}
  held = a.get("kustomize.toolkit.fluxcd.io/reconcile") == "disabled"
  for k in c["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"]:
    if "wires-publisher/cluster-wires" in k["image"]:
      print(c["metadata"]["name"], c["spec"].get("suspend", False), k["image"].split("@")[-1], "held" if held else "free")'
}
# counts: total, free, free-on-new, free-on-old, held, held-on-old
counts() { images | awk -v n="$NEW" -v o="$OLD" '{t++} $4=="free"{f++; if($3==n)fn++; if($3==o)fo++} $4=="held"{h++; if($3==o)ho++} END{printf "%d %d %d %d %d %d\n",t,f,fn,fo,h,ho}'; }

rollback() {
  log "== ROLLBACK: $1"
  local W; W=$(mktemp -d "${TMPDIR:-/tmp}/wires-v14-rb.XXXXXX")
  git -C "$REPO" fetch -q origin && git -C "$REPO" worktree add -q --detach "$W" origin/main \
    && git -C "$W" revert --no-edit "$PIN" >/dev/null && git -C "$W" push -q origin HEAD:main \
    && log "revert pushed: $(git -C "$W" rev-parse HEAD)" || { log "ROLLBACK PUSH FAILED: revert $PIN by hand"; exit 3; }
  flux reconcile source git cluster-wires -n flux-system >/dev/null 2>&1 || true
  flux reconcile kustomization mypka-wires-source -n flux-system --with-source >/dev/null 2>&1 || true
  flux reconcile kustomization mypka-wires -n mypka --with-source >/dev/null 2>&1 || true
  for i in $(seq 1 30); do
    read -r t f fn fo h ho <<<"$(counts)"; [ "$fo" = "$f" ] && [ "$ho" = "$h" ] && break; sleep 20
  done
  images | sed 's/sha256:\(........\)[0-9a-f]*/\1/' | tee -a "$EV"
  read -r t f fn fo h ho <<<"$(counts)"
  [ "$fo" = "$f" ] && [ "$ho" = "$h" ] && log "ROLLBACK OK: $t/$t on ${OLD:7:8} ($h held)" || log "ROLLBACK NOT CONFIRMED"
  exit 1
}

git -C "$REPO" fetch -q origin
git -C "$REPO" merge-base --is-ancestor "$PIN" origin/main || { log "refusing: $PIN not on origin/main"; exit 2; }

log "== 1 flux"
flux reconcile kustomization mypka-wires-source -n flux-system --with-source >/dev/null 2>&1
flux reconcile source git cluster-wires -n flux-system >/dev/null 2>&1
flux reconcile kustomization mypka-wires -n mypka --with-source >/dev/null 2>&1
ok=0
for i in $(seq 1 30); do
  SRC=$(kubectl -n flux-system get gitrepository cluster-wires -o jsonpath='{.status.artifact.revision}')
  KS=$(kubectl -n mypka get kustomization mypka-wires -o jsonpath='{.status.lastAppliedRevision} {.status.conditions[?(@.type=="Ready")].status}')
  case "$SRC|$KS" in *"$CW"*"|"*"$CW True") ok=1; break;; esac; sleep 20
done
log "source $SRC"; log "kustomization $KS"
[ $ok = 1 ] || rollback "Flux not Ready on $CW"

log "== 2 readback"
images | sed 's/sha256:\(........\)[0-9a-f]*/\1/' | tee -a "$EV"
read -r t f fn fo h ho <<<"$(counts)"
log "total $t; not-held $f, on new $fn (expect $f); held $h ($(images | awk '$4=="held"{printf "%s ",$1}')), on old $ho (expect $h)"
log "held wires get ${NEW:7:8} only after the hold is lifted; then Argus C2 (open check on the change)"
[ "$t" -gt 0 ] && [ "$fn" = "$f" ] && [ "$ho" = "$h" ] || rollback "image readback (hold-aware)"

log "== 3 C1 debug env (CronJobs + Jobs, names only)"
c1=$(kubectl -n mypka get cronjob,job -o json | python3 -I -c 'import json,re,sys
n=0
def walk(o):
  global n
  if isinstance(o,dict):
    if "name" in o and ("value" in o or "valueFrom" in o) and re.fullmatch(r"DEBUG|DEBUGP|PKA_ORTHO_DEBUG_CONTENT|.*ORTHO_DEBUG.*",str(o["name"])): n+=1
    for v in o.values(): walk(v)
  elif isinstance(o,list):
    for v in o: walk(v)
walk(json.load(sys.stdin)); print(n)')
log "C1 debug env vars: $c1 (expect 0)"
[ "$c1" = 0 ] || rollback "C1 debug env present"

log "== 4 manual run per live wire"
fail=0
for w in $(images | awk '$2=="False" && $4=="free"{print $1}'); do
  j="$w-canary-v14-$(date -u +%H%M%S)"
  kubectl -n mypka create job "$j" --from=cronjob/"$w" >/dev/null || { log "$w: create failed"; fail=1; continue; }
  kubectl -n mypka wait --for=condition=complete job/"$j" --timeout=600s >/dev/null 2>&1; rc=$?
  img=$(kubectl -n mypka get pods -l job-name="$j" -o jsonpath='{.items[*].status.containerStatuses[*].imageID}' | grep -o 'sha256:[0-9a-f]*' | head -1)
  ex=$(kubectl -n mypka get pods -l job-name="$j" -o jsonpath='{.items[*].status.containerStatuses[*].state.terminated.exitCode}')
  log "$w job $j complete_rc=$rc exitCode=[$ex] child ${img:7:8}"
  [ $rc = 0 ] && [ "$ex" = 0 ] || fail=1
done
[ $fail = 0 ] || rollback "manual run failed"
log "RESULT OK: $fn/$f not-held on ${NEW:7:8}, $ho/$h held on ${OLD:7:8}, C1 0, live wires exit 0. Open: C2 after ortho's first run (hold until after 2026-12-11)."
