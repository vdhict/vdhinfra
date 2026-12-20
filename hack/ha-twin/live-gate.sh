#!/usr/bin/env bash
# Read-only gate before a live change: exit 0 only when LOCAL_FILE has a fresh twin pass stamp
# (< 24h) for REL and live /config/REL still has the base hash seen at twin-apply time.
# Usage: live-gate.sh REL_PATH LOCAL_FILE ; the caller then applies live with the normal snapshot/readback flow.
set -euo pipefail
REL=${1:?rel}; LOCAL=${2:?local}
NEW=$(sha256sum "$LOCAL" | cut -d' ' -f1); ST=$HOME/.ha-twin/pass/$NEW.json
[ -f "$ST" ] || { echo "GATE CLOSED: no twin pass for this file"; exit 1; }
python3 - "$ST" "$REL" <<'PY' || { echo "GATE CLOSED: stamp stale or for another path"; exit 1; }
import json,sys,time
s=json.load(open(sys.argv[1])); assert s["rel"]==sys.argv[2] and time.time()-s["time"]<86400
PY
CUR=$(kubectl -n home-automation exec deploy/home-assistant -- sha256sum "/config/$REL" 2>/dev/null | cut -d' ' -f1 || true)
BASE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["base_live_sha"])' "$ST")
[ "$CUR" = "$BASE" ] || { echo "GATE CLOSED: live file changed since the twin test (rebase and retest)"; exit 1; }
echo "GATE OPEN for $REL (${NEW:0:12})"
