#!/usr/bin/env bash
# Readback for the vdhwslin01 waker install (wq-151, Argus P4). Read-only; prints names, hashes and counts only.
#
#   waker-readback.sh [<commit>]       run after `install-waker.sh <commit> --load`, or any time to re-check
#
# Checks (exit 1 on the first failure):
#   1. a fresh waker log line (newer than this script's start; waits up to 3 minutes for the first run) with a normal
#      jobs query: no "query failed", no "SELF-CHECK FAILED";
#   2. launchd: the job is loaded and its last exit code is 0 (read after that line);
#   3. INSTALLED sha256 == sha256 of the installed waker; INSTALLED kubectl_sha256 == sha256 of the kubectl copy;
#   4. the plist in LaunchAgents holds the pinned kubectl path and its sha256;
#   5. `vdhwslin01-waker.py --queue-json` (pins from INSTALLED) answers {"ok": true, ...} through the pinned kubectl.
# Env for tests: H (home), WAKER_LOG, READBACK_WAIT_S (default 190).
set -euo pipefail
H="${H:-${WAKER_HOME:-$HOME}}"
DEST="$H/.local/libexec/vdhwslin01-waker"
LA="$H/Library/LaunchAgents/net.vdhict.vdhwslin01-waker.plist"
LOG="${WAKER_LOG:-$H/Library/Logs/vdhwslin01-waker.log}"
LABEL="net.vdhict.vdhwslin01-waker"
WAIT="${READBACK_WAIT_S:-190}"
fail() { echo "READBACK FAILED: $*" >&2; exit 1; }
meta() { sed -n "s/^$1=//p" "$DEST/INSTALLED" | head -1; }
start_epoch="$(date +%s)"

[[ -f "$DEST/INSTALLED" ]] || fail "no $DEST/INSTALLED"
want_commit="${1:-}"
[[ -z "$want_commit" || "$(meta commit)" == "$want_commit"* ]] || fail "INSTALLED commit $(meta commit) != $want_commit"

# 3. hashes
wsha="$(shasum -a 256 "$DEST/vdhwslin01-waker.py" | cut -d' ' -f1)"
[[ "$wsha" == "$(meta sha256)" ]] || fail "INSTALLED sha256 does not match the waker file"
ksha="$(shasum -a 256 "$(meta kubectl)" | cut -d' ' -f1)"
[[ "$ksha" == "$(meta kubectl_sha256)" ]] || fail "INSTALLED kubectl_sha256 does not match the kubectl copy"
[[ "$(meta kubectl)" == "$DEST/kubectl" ]] || fail "INSTALLED kubectl path is not the pinned copy"
echo "ok: INSTALLED waker sha256 ${wsha:0:16} and kubectl $(meta kubectl_version) sha256 ${ksha:0:16} match the files"

# 4. plist content
[[ -f "$LA" ]] || fail "no plist in LaunchAgents"
plutil -lint "$LA" >/dev/null || fail "plist does not lint"
grep -q "<string>$DEST/kubectl</string>" "$LA" || fail "plist does not hold the pinned kubectl path"
grep -q "<string>$ksha</string>" "$LA" || fail "plist does not hold the kubectl sha256"
grep -q "<string>$wsha</string>" "$LA" || fail "plist does not hold the waker sha256"
echo "ok: plist holds the pinned kubectl path and both sha256 values"

# 2. a fresh waker log line (newer than the start of this readback) with a plain jobs query
lepoch=0; last=""
for _ in $(seq 1 "$WAIT"); do
  last="$(tail -n 1 "$LOG" 2>/dev/null || true)"
  ts="${last%% *}"
  lepoch="$(date -j -u -f '%Y-%m-%dT%H:%M:%SZ' "$ts" +%s 2>/dev/null || echo 0)"
  if (( lepoch >= start_epoch )); then break; fi
  sleep 1
done
(( lepoch >= start_epoch )) || fail "no fresh waker log line within ${WAIT}s (last: ${last:0:100})"
case "$last" in
  *"query failed"*|*"SELF-CHECK FAILED"*|*"refus"*) fail "fresh waker line is not a normal jobs query: ${last:0:140}";;
  *"waker: box="*) ;;
  *) fail "fresh waker line has no box= result: ${last:0:140}";;
esac
echo "ok: fresh log line with a plain jobs query: ${last:21:100}"

# 1. launchd state, read AFTER the fresh line so that last exit code belongs to that run
domain="gui/$(id -u)"
printed="$(launchctl print "$domain/$LABEL" 2>/dev/null)" || fail "job $LABEL is not loaded"
state="$(printf '%s\n' "$printed" | sed -n 's/^[[:space:]]*state = //p' | head -1)"
lexit="$(printf '%s\n' "$printed" | sed -n 's/^[[:space:]]*last exit code = //p' | head -1)"
[[ "$lexit" == "0" ]] || fail "launchd last exit code is '$lexit' (state '$state')"
echo "ok: launchd state '$state', last exit code 0"

# 5. queue-json through the pinned kubectl
out="$(/usr/bin/python3 -I "$DEST/vdhwslin01-waker.py" --queue-json 2>&1 | tail -n 1 || true)"
case "$out" in
  '{"ok": true'*) echo "ok: --queue-json answers ok (${out:0:90})";;
  *) fail "--queue-json did not answer ok: ${out:0:140}";;
esac
echo "READBACK OK"
