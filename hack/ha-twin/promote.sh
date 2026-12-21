#!/usr/bin/env bash
# Promote a Home Assistant image from the TWIN to LIVE (design step 7, AGR-126). Produces a GIT CHANGE to the live
# HelmRelease image pin and nothing else: it never applies, pushes, restarts or writes to a cluster (kubectl is only
# used for get and read-only exec). Live HA is read once, for the .storage versions.
# Usage: promote.sh [--check-only] [--commit]      (Mini, kubectl from mise, run in a checkout that is NOT on main)
# Gates, all must hold (exit 1 names the first that does not):
#   1  the twin pin in git is newer than the live pin, both exactly "tag: YYYY.M.P@sha256:<64 hex>"
#   2  the twin Deployment RUNS that exact image and is ready (git is not enough: Flux must have applied it)
#   3  soak: the twin's current helm revision is at least PROMOTE_SOAK_HOURS old (default 24; HelmRelease
#      status.history[0].lastDeployed, derived)
#   4  twin-check.sh passes now (T1 to T6)
# Then it prints the .storage version differences twin versus live (they decide the rollback route, runbook
# home-assistant-upgrade.md) and rewrites the ONE live tag line. --commit commits that on the current branch (refused
# on main/master, and when the live file already had local changes). The rollout itself follows the upgrade runbook.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=${PROMOTE_REPO:-$(cd "$HERE/../.." && pwd)}
LIVE_HR=$REPO/kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml
TWIN_HR=$REPO/kubernetes/main/apps/ha-twin/ha-twin/app/helmrelease.yaml
SOAK=${PROMOTE_SOAK_HOURS:-24}
TWIN_CHECK=${TWIN_CHECK:-$HERE/twin-check.sh}
CHECK_ONLY=0; COMMIT=0
for a in "$@"; do case "$a" in --check-only) CHECK_ONLY=1;; --commit) COMMIT=1;; *) echo "unknown argument: $a" >&2; exit 2;; esac; done
no() { echo "PROMOTE REFUSED: $1" >&2; exit 1; }

pin() { # file -> the single pin "YYYY.M.P@sha256:<64>" or fail
  local n; n=$(grep -c -E '^[[:space:]]+tag: [0-9]{4}\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}[[:space:]]*$' "$1" 2>/dev/null)
  [ "$n" = 1 ] || return 1
  grep -E '^[[:space:]]+tag: [0-9]{4}\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}[[:space:]]*$' "$1" | sed -E 's/^[[:space:]]+tag: ([^[:space:]]+).*/\1/'
}
LIVE_PIN=$(pin "$LIVE_HR") || no "live HelmRelease does not hold exactly one pinned HA tag"
TWIN_PIN=$(pin "$TWIN_HR") || no "twin HelmRelease does not hold exactly one pinned HA tag"
LV=${LIVE_PIN%%@*}; TV=${TWIN_PIN%%@*}
echo "live $LV, twin $TV"
if [ "$LIVE_PIN" = "$TWIN_PIN" ]; then echo "nothing to promote: live and twin pin the same image"; exit 0; fi
python3 - "$LV" "$TV" <<'PY' || no "the twin version is not newer than live (downgrade or digest-only change)"
import sys
v = lambda s: tuple(int(x) for x in s.split("."))
sys.exit(0 if v(sys.argv[2]) > v(sys.argv[1]) else 1)
PY

# gate 2: the twin runs it
# One object, one read: image, ready, updated and total replicas, generation and observed generation. The image counts
# only when that same revision is fully rolled out (a rollout in progress has the new image in the spec and the old
# pods ready).
RUN=$(kubectl -n ha-twin get deploy ha-twin -o jsonpath='{.spec.template.spec.containers[0].image}|{.status.readyReplicas}|{.status.updatedReplicas}|{.status.replicas}|{.metadata.generation}|{.status.observedGeneration}' 2>/dev/null) || no "twin Deployment unreadable"
IFS='|' read -r R_IMG R_READY R_UPD R_REPL R_GEN R_OBS <<<"$RUN"
case "$R_IMG" in *":$TWIN_PIN") ;; *) no "the twin does not run $TV yet (running: ${R_IMG:-unknown}); wait for Flux";; esac
[[ $R_READY =~ ^[1-9][0-9]*$ ]] && [ "$R_READY" = "$R_UPD" ] && [ "$R_READY" = "$R_REPL" ] && [ -n "$R_GEN" ] && [ "$R_GEN" = "$R_OBS" ] \
  || no "the twin runs $TV but that revision is not fully rolled out and ready (ready=${R_READY:-0} updated=${R_UPD:-0} replicas=${R_REPL:-0})"

# gate 3: soak
DEP=$(kubectl -n ha-twin get helmrelease ha-twin -o jsonpath='{.status.history[0].lastDeployed}' 2>/dev/null) || no "twin helm history unreadable"
LEFT=$(python3 - "$DEP" "$SOAK" <<'PY'
import datetime, sys, time
try:
    t = datetime.datetime.strptime(sys.argv[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
except Exception:
    print("unknown"); sys.exit(0)
left = float(sys.argv[2]) * 3600 - (time.time() - t)
print("0" if left <= 0 else "%.1f" % (left / 3600))
PY
)
[ "$LEFT" != unknown ] || no "twin deploy time unknown (unknown is not soaked)"
[ "$LEFT" = 0 ] || no "soak: the twin has run $TV for less than ${SOAK}h, $LEFT h to go"

# gate 4: twin-check now
TCOUT=$(mktemp "${TMPDIR:-/tmp}/promote-twin-check.XXXXXX") || no "cannot create a temp file"
trap 'rm -f "$TCOUT"' EXIT
bash "$TWIN_CHECK" >"$TCOUT" 2>&1; crc=$?
tail -2 "$TCOUT"
[ "$crc" = 0 ] || no "twin-check fails on the twin"
echo "gates passed: twin runs $TV, soaked at least ${SOAK}h, twin-check PASS"

# information for the rollback route: .storage versions, names and numbers only
SV='cd /config/.storage 2>/dev/null && for f in *; do python3 -c '"'"'import json,sys;d=json.load(open(sys.argv[1]));print(sys.argv[1],d.get("version"),d.get("minor_version"))'"'"' "$f" 2>/dev/null; done'
TS=$(kubectl -n ha-twin exec deploy/ha-twin -- sh -c "$SV" 2>/dev/null | sort)
LS=$(kubectl -n home-automation exec deploy/home-assistant -- sh -c "$SV" 2>/dev/null | sort)
if [ -z "$TS" ] || [ -z "$LS" ]; then echo "storage versions: unknown (twin or live unreadable), assume the VolumeSnapshot route"
else MOVED=$(diff <(echo "$TS") <(echo "$LS") | grep -c '^<' || true); echo "storage versions moved on the twin versus live: $MOVED file(s)"
  [ "$MOVED" = 0 ] || diff <(echo "$TS") <(echo "$LS") | grep '^[<>]' | head -20; fi

[ "$CHECK_ONLY" = 1 ] && { echo "check-only: live file not changed"; exit 0; }
BR=$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null)
if [ "$COMMIT" = 1 ]; then
  case "$BR" in main|master|HEAD|"") no "--commit on branch '$BR' refused: use a promotion branch";; esac
  [ -z "$(git -C "$REPO" status --porcelain -- "$LIVE_HR")" ] || no "the live HelmRelease already has local changes"
fi
python3 - "$LIVE_HR" "$LIVE_PIN" "$TWIN_PIN" <<'PY' || no "could not rewrite the live pin"
import re, sys
p, old, new = sys.argv[1:]
t = open(p).read()
pat = re.compile(r"^([ \t]+tag: )" + re.escape(old) + r"([ \t]*)$", re.M)
assert len(pat.findall(t)) == 1
open(p, "w").write(pat.sub(lambda m: m.group(1) + new + m.group(2), t))
PY
git -C "$REPO" diff --stat -- "$LIVE_HR" | tail -1
if [ "$COMMIT" = 1 ]; then
  git -C "$REPO" add -- "$LIVE_HR" && git -C "$REPO" commit -q -m "home-assistant: promote $TV from the twin (twin-check PASS, soak ${SOAK}h, storage versions moved: ${MOVED:-unknown})" -- "$LIVE_HR" \
    || no "git add or commit failed: the live file is rewritten but NOT committed"
  echo "committed on $BR (not pushed)"
fi
echo "NOT APPLIED. Next: open the change, then the upgrade runbook (docs/runbooks/home-assistant-upgrade.md): VolumeSnapshot first, wait loop on /api/config RUNNING, readback."
