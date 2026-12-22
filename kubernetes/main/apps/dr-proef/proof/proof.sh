#!/usr/bin/env bash
# Runs the real 30-restore-volsync-app.sh against the made-up app dr-proef. The only change to the scripts: the app
# table in lib.sh is replaced by one row. Any step that does not hold ends in DR-PROOF FAIL.
set -euo pipefail
export WORK=${WORK:-/work} TOOLS=${TOOLS:-/tools}
SCRIPTS=${SCRIPTS:-/scripts} TREE=${TREE:-/tree} RESULT=${RESULT:-/dev/termination-log} POLL=${POLL:-5}
N=dr-proef PVC=dr-proef-data phase=setup reason=""

finish() {
  local rc=$?
  trap - EXIT
  if [[ $rc == 0 && $phase == done ]]; then
    msg="DR-PROOF PASS as_of=$as_of $detail"
  else
    [[ $rc != 0 ]] || rc=1
    msg="DR-PROOF FAIL phase=$phase reason=${reason:-exit $rc}"
  fi
  echo "$msg" | tee "$RESULT"
  exit "$rc"
}
trap finish EXIT
fail() { reason=$*; exit 1; }
step() { phase=$1; echo "DR-PROOF step $1"; }
epoch() { python3 -c 'import datetime as d,sys; print(int(d.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00")).timestamp()))' "$1"; }
get() { kubectl -n $N get "$@"; }
pvc_uid() { get pvc $PVC -o jsonpath='{.metadata.uid}'; }
paused() { get replicationsource $N -o jsonpath='{.spec.paused}'; }
marker() { get pvc $PVC -o jsonpath='{.metadata.annotations.dr\.vdhinfra/restored}'; }
found() { kubectl -n $N logs "$(get pods -l app.kubernetes.io/name=$N --field-selector=status.phase=Running -o name)" | grep '^FOUND '; }
field() { sed -n "s/.* $2=\([^ ]*\).*/\1/p" <<< "$1"; }

# until_true <seconds> <what> <command...>
until_true() {
  local limit=${PROOF_LIMIT:-$1} what=$2 end
  shift 2
  end=$((SECONDS + limit))
  until "$@"; do
    (( SECONDS < end )) || fail "timeout: $what"
    sleep "$POLL"
  done
}
canary_back() { [[ $(get configmap $N-canary -o jsonpath='{.data.value}') == from-git ]]; }
# Break a value that Flux owns and wait until Flux restores it: from then on Flux has applied everything again.
flux_applied_again() {
  kubectl -n $N patch configmap $N-canary --type merge -p '{"data":{"value":"broken-by-proof"}}' > /dev/null
  ! canary_back || fail "canary was not broken"
  until_true 1500 "Flux did not apply again" canary_back
}
# A successful sync that STARTED after the made-up files were on the volume.
backup_with_data() {
  local json
  json=$(get replicationsource $N -o json) || return 1
  as_of=$(python3 -c '
import datetime as d, json, re, sys
s = json.loads(sys.argv[1]).get("status") or {}
last, took = s.get("lastSyncTime"), s.get("lastSyncDuration")
if not last or not took or (s.get("latestMoverStatus") or {}).get("result") != "Successful":
    sys.exit(1)
unit = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
secs = sum(float(n) * unit[u] for n, u in re.findall(r"([0-9.]+)(ms|h|m|s)", took))
start = d.datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp() - secs
if start <= int(sys.argv[2]) + 1:
    sys.exit(1)
print(last)' "$json" "$1")
}
restore() { env FORCE=1 DR_STATE_DIR="$WORK/state" "$@" bash "$dr/30-restore-volsync-app.sh" $N; }

dr=$WORK/repo/hack/disaster-recovery
app=$WORK/repo/kubernetes/main/apps/dr-proef
mkdir -p "$dr" "$app/app" "$WORK/bin"
cp "$SCRIPTS/30-restore-volsync-app.sh" "$dr/"
cp "$TREE/install.yaml" "$app/"
for f in kustomization backup networkpolicy repository workload; do cp "$TREE/$f.yaml" "$app/app/"; done
python3 - "$SCRIPTS/lib.sh" "$dr/lib.sh" <<'PY'
import re, sys
row = "dr-proef dr-proef dr-proef-data dr-proef-app dr-proef/app dr-proef/install.yaml dr-proef 1Gi git deployment 1"
new, n = re.subn(r"^VOLSYNC_APPS=\(\n.*?^\)$", 'VOLSYNC_APPS=(\n  "%s"\n)' % row, open(sys.argv[1]).read(), flags=re.S | re.M)
if n != 1:
    sys.exit("expected exactly one app table in lib.sh")
open(sys.argv[2], "w").write(new)
PY
cp "$SCRIPTS/flux-gate.sh" "$WORK/bin/flux"
chmod +x "$WORK/bin/flux"
export PATH="$WORK/bin:$TOOLS:$PATH"

step backup
kubectl -n $N rollout status deployment/$N --timeout=600s
first=$(found) || fail "workload reported nothing"
until_true 1800 "no successful backup of the made-up data" backup_with_data "$(field "$first" started)"
old=$(pvc_uid)
[[ -z $(marker) ]] || fail "volume was restored before: delete claim dr-proef-data first, Flux makes a new one"
until_true 120 "clock" eval '(( $(date +%s) > $(epoch "$as_of") + ${PROOF_MARGIN:-30} ))'

# Does Flux leave the pause of set_paused (field manager dr-restore) alone? The real function from lib.sh.
step pause-survives-flux
( source "$dr/lib.sh"; lookup_app $N; set_paused true )
[[ $(paused) == true ]] || fail "source is not paused"
flux_applied_again
[[ $(paused) == true ]] || fail "Flux removed the pause"

step restore
restore DR_RESTORE_AS_OF="$as_of" || fail "30-restore-volsync-app.sh failed"
new=$(pvc_uid)
[[ -n $new && $new != "$old" ]] || fail "volume was not replaced"
[[ $(get pvc $PVC -o jsonpath='{.spec.dataSource.kind}') == VolumeSnapshot ]] || fail "volume does not come from a snapshot"
[[ $(marker) == "$as_of" ]] || fail "marker is missing or wrong"
[[ $(paused) == false ]] || fail "source is still paused"
[[ $(tr '\n' ' ' < "$WORK/flux-calls") == "suspend resume " ]] || fail "script did not ask for suspend, then resume"

step data
second=$(found) || fail "workload reported nothing after the restore"
[[ $(field "$second" seed) == ok && $(field "$second" files) == 20 ]] || fail "files not intact: $second"
beat=$(field "$second" last_beat)
# The old volume kept writing until the restore. Older than the chosen moment = really the backup.
(( beat > 0 && beat <= $(epoch "$as_of") )) || fail "data is newer than the backup: $second"

step marker-survives-flux
flux_applied_again
[[ $(marker) == "$as_of" ]] || fail "Flux removed the marker"
[[ $(pvc_uid) == "$new" ]] || fail "volume was replaced again"
[[ $(paused) == false ]] || fail "source is paused after Flux"
[[ $(get replicationsource $N -o jsonpath='{.spec.trigger.schedule}{.spec.trigger.manual}') == '*/10 * * * *' ]] ||
  fail "source is not on its schedule"

step refuses-second-restore
if restore DR_RESTORE_AS_OF=2026-01-01T00:00:00Z; then fail "another moment was accepted"; fi
[[ $(pvc_uid) == "$new" ]] || fail "refused restore still replaced the volume"
restore || fail "second run on a restored volume failed"
[[ $(pvc_uid) == "$new" ]] || fail "second run replaced the volume"

detail="files=20 last_beat=$beat pause=kept marker=kept not-proven=flux-suspend-resume"
phase=done
