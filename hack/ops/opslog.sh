#!/bin/bash
# wq-342: the ONLY way to write the ops change/incident log from a workstation.
# Runs ops/ops in a dedicated worktree that sits on origin/main (detached), fast-forwards first,
# then commits and pushes the appended lines to main, retrying on a non-fast-forward push.
# Read-only subcommands (status, change show, ...) work too and push nothing.
#   setup once:  git -C ~/Code/homelab-migration/vdhinfra worktree add --detach ~/Code/homelab-migration/vdhinfra-opslog origin/main
#   use:         hack/ops/opslog.sh change new <resource> <risk> --actor infra-ops --summary "..."
# Env: OPSLOG_WT (worktree path), OPSLOG_NOPUSH=1 (commit only, for tests).
set -uo pipefail
WT="${OPSLOG_WT:-$HOME/Code/homelab-migration/vdhinfra-opslog}"
LOGS=(ops/changes.jsonl ops/incidents.jsonl)
[ -e "$WT/.git" ] || { echo "STOP: no ops-log worktree at $WT (see setup line in $0)" >&2; exit 2; }
cd "$WT" || exit 2
g() { git -C "$WT" "$@"; }
sync() {
  g fetch -q origin +refs/heads/main:refs/remotes/origin/main || { echo "STOP: fetch failed" >&2; return 1; }
  g diff --quiet -- "${LOGS[@]}" && g diff --cached --quiet -- "${LOGS[@]}" \
    || { echo "STOP: uncommitted ops log lines in $WT; commit+push them first" >&2; return 1; }
  # local commits not yet on main are rebased (union driver), otherwise fast-forward
  if [ -n "$(g rev-list origin/main..HEAD)" ]; then g rebase -q origin/main || { g rebase --abort; echo "STOP: rebase failed" >&2; return 1; }
  else g checkout -q --detach origin/main || return 1; fi
}
sync || exit 1
before=$(g rev-parse HEAD)
python3 "$WT/ops/ops" "$@"; rc=$?
[ $rc -eq 0 ] || exit $rc
g diff --quiet -- "${LOGS[@]}" && exit 0          # read-only command
g add -- "${LOGS[@]}" && g commit -q -m "ops(log): ops/ops ${1:-} ${2:-} (opslog)" -- "${LOGS[@]}" || exit 1
newids=$(python3 -I - "$WT" "$before" <<'PY'
import json, subprocess, sys
wt, before = sys.argv[1], sys.argv[2]
def ids(rev):
    out = set()
    for f in ("ops/changes.jsonl", "ops/incidents.jsonl"):
        r = subprocess.run(["git", "-C", wt, "show", f"{rev}:{f}"], capture_output=True, text=True)
        out |= {json.loads(l).get("chg") or json.loads(l).get("inc") for l in r.stdout.splitlines() if l.strip()}
    return out
print(" ".join(sorted(i for i in ids("HEAD") - ids(before) if i)))
PY
)
[ "${OPSLOG_NOPUSH:-0}" = 1 ] && { echo "opslog: committed $(g rev-parse --short HEAD) (no push) new=$newids"; exit 0; }
for try in 1 2 3 4 5; do
  g push -q origin HEAD:refs/heads/main && { echo "opslog: pushed $(g rev-parse --short HEAD) to main"; exit 0; }
  echo "opslog: push rejected (try $try), rebasing on origin/main" >&2
  sync || exit 1
  # an id this commit introduced must not have appeared on main meanwhile (other writer, same id)
  dup=$(python3 -I - "$WT" "$before" "$newids" <<'PY'
import json, subprocess, sys
wt, mine = sys.argv[1], set(sys.argv[3].split())
for f in ("ops/changes.jsonl", "ops/incidents.jsonl"):
    r = subprocess.run(["git", "-C", wt, "show", f"origin/main:{f}"], capture_output=True, text=True)
    for l in r.stdout.splitlines():
        if l.strip():
            e = json.loads(l); i = e.get("chg") or e.get("inc")
            if i in mine: print(i); mine.discard(i)
PY
)
  if [ -n "$dup" ]; then echo "STOP: id(s) $dup were taken on main meanwhile; run 'git -C $WT reset --hard origin/main' and redo the ops/ops call" >&2; exit 3; fi
done
echo "STOP: push failed 5 times; commit $(g rev-parse --short HEAD) stays local in $WT" >&2; exit 1
