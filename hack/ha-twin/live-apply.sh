#!/usr/bin/env bash
# The ONE way a twin-tested config file reaches live HA (Argus V4). Normally called by `ha-cli.sh apply`.
# Usage: HA_TARGET=live live-apply.sh REL_PATH LOCAL_FILE
# Steps: HA_TARGET guard -> private copy of LOCAL -> live-gate on the copy -> stage in the pod -> ONE exec that
# re-checks the live hash, snapshots to REL.pre-twin-<ts>, and swaps -> live check_config -> roll back on failure.
# It never restarts or reloads HA: that is the Hestia flow (skill hestia, After a config edit) and keeps its own gate.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/gate-lib.sh"
[ "${HA_TARGET:-}" = live ] || { echo "refused: set HA_TARGET=live to say you mean production" >&2; exit 2; }
REL=${1:?rel}; LOCAL=${2:?local}
rel_ok "$REL" || { echo "refused path (not on the allowlist): $REL" >&2; exit 2; }
[ -f "$LOCAL" ] || { echo "no such file" >&2; exit 2; }
umask 077; TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
cp "$LOCAL" "$TMP/f"                                   # gate and apply see the same bytes
bash "$HERE/live-gate.sh" "$REL" "$TMP/f" || exit 1
NEW=$(sha256sum "$TMP/f" | cut -d' ' -f1)
BASE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["base_live_sha"])' "$HOME/.ha-twin/pass/$NEW.json")
TS=$(date -u +%Y%m%dT%H%M%SZ)
LIVE="kubectl -n home-automation exec"
$LIVE -i deploy/home-assistant -- sh -c 'cat > "/config/$0.twin-new"' "$REL" < "$TMP/f"
set +e
$LIVE deploy/home-assistant -- sh -c '
  cd /config; rel=$0; base=$1; ts=$2
  if [ -f "$rel" ]; then cur=$(sha256sum "$rel" | cut -d" " -f1); else cur=new; fi
  [ "$cur" = "$base" ] || { rm -f "$rel.twin-new"; echo "HASH CHANGED, not applied"; exit 9; }
  [ "$cur" = new ] || cp -p "$rel" "$rel.pre-twin-$ts"
  mv "$rel.twin-new" "$rel"' "$REL" "$BASE" "$TS"
rc=$?
set -e
[ $rc -eq 0 ] || { echo "LIVE APPLY REFUSED (rc=$rc): live untouched"; exit 1; }
set +e
$LIVE deploy/home-assistant -- python3 -m homeassistant --script check_config -c /config >/dev/null 2>&1
cc=$?
set -e
if [ $cc -ne 0 ]; then
  $LIVE deploy/home-assistant -- sh -c 'cd /config; if [ "$1" = new ]; then rm -f "$0"; else mv "$0.pre-twin-$2" "$0"; fi' "$REL" "$BASE" "$TS"
  echo "LIVE check_config FAILED (rc=$cc): rolled back"; exit 1
fi
echo "APPLIED $REL (${NEW:0:12}); snapshot $REL.pre-twin-$TS; HA not restarted: continue with the hestia After-a-config-edit flow"
