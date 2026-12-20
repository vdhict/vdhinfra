#!/usr/bin/env bash
# Read-only gate before a live change: exit 0 only when
#   - REL is on the path allowlist,
#   - LOCAL_FILE has a twin pass stamp younger than 24h for this REL,
#   - the twin seed is younger than 24h (Argus V5),
#   - live /config/REL is READABLE and still has the base hash seen at twin-apply time
#     ("new" = file absent then and now). An unreadable or empty live hash closes the gate (Argus V2).
# Usage: live-gate.sh REL_PATH LOCAL_FILE. Called by live-apply.sh; run by hand it only reports.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/gate-lib.sh"
REL=${1:?rel}; LOCAL=${2:?local}
closed() { echo "GATE CLOSED: $1"; exit 1; }
rel_ok "$REL" || closed "path not on the allowlist"
[ -f "$LOCAL" ] || closed "no such local file"
NEW=$(sha256sum "$LOCAL" | cut -d' ' -f1); ST=$HOME/.ha-twin/pass/$NEW.json
[ -f "$ST" ] || closed "no twin pass for this file"
python3 - "$ST" "$REL" <<'PY' || closed "stamp stale, for another path, or without a base"
import json, re, sys, time
s = json.load(open(sys.argv[1]))
assert s["rel"] == sys.argv[2] and 0 <= time.time() - s["time"] < 86400
assert re.fullmatch(r"[0-9a-f]{64}|new", s["base_live_sha"])
PY
seed_fresh || closed "twin seed older than 24h or unknown (reseed, then twin-apply again)"
BASE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["base_live_sha"])' "$ST")
CUR=$(live_hash "$REL") || closed "live file not readable (unknown is not unchanged)"
[ -n "$CUR" ] && [ "$CUR" = "$BASE" ] || closed "live file changed since the twin test (rebase and retest)"
echo "GATE OPEN for $REL (${NEW:0:12})"
