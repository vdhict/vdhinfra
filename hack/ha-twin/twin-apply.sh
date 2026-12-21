#!/usr/bin/env bash
# Apply one config-file change to the TWIN only, gate it, and stamp a pass for the live-gate (design step 6).
# Usage: twin-apply.sh REL_PATH LOCAL_FILE     e.g. twin-apply.sh automations.yaml /tmp/new-automations.yaml
# Never touches live HA: live is only read (kubectl exec sha256sum) to record the base hash.
# On TWIN PASS writes ~/.ha-twin/pass/<sha256 of LOCAL_FILE>.json (rel, base_live_sha, time).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/gate-lib.sh"
REL=${1:?relative path under /config}; LOCAL=${2:?local file}
rel_ok "$REL" || { echo "refused path (not on the allowlist): $REL" >&2; exit 2; }
[ -f "$LOCAL" ] || { echo "no such file" >&2; exit 2; }
seed_fresh || { echo "twin seed older than 24h or unknown: run seed-export.sh and seed-load.sh first" >&2; exit 2; }
# A new seed generation has a new baseline: take it on the clean twin BEFORE the change goes in (never after).
bash "$HERE/twin-check.sh" --baseline-only || { echo "twin is not healthy before the change: nothing applied" >&2; exit 2; }
NEW=$(sha256sum "$LOCAL" | cut -d' ' -f1)
BASE=$(live_hash "$REL") || { echo "live base hash unreadable: nothing applied" >&2; exit 2; }
kube_put ha-twin ha-twin "$REL" new "$LOCAL" || { echo "twin copy failed or its sha256 differs from the source: nothing applied" >&2; exit 2; }
kubectl -n ha-twin exec deploy/ha-twin -- sh -c 'mv "/config/$0.new" "/config/$0"' "$REL"
kubectl -n ha-twin rollout restart deploy/ha-twin >/dev/null
kubectl -n ha-twin rollout status deploy/ha-twin --timeout=300s >/dev/null
OUT=$(mktemp); trap 'rm -f "$OUT"' EXIT
ok=0
for i in $(seq 1 6); do if bash "$HERE/twin-check.sh" >"$OUT" 2>&1; then ok=1; break; fi; sleep 10; done
tail -12 "$OUT"
[ "$ok" = 1 ] || { echo "TWIN FAIL: nothing stamped; live untouched"; exit 1; }
mkdir -p ~/.ha-twin/pass; chmod 700 ~/.ha-twin/pass
printf '{"rel":"%s","new_sha":"%s","base_live_sha":"%s","time":%s}\n' "$REL" "$NEW" "$BASE" "$(date +%s)" > ~/.ha-twin/pass/$NEW.json
echo "PASS stamped $NEW (base ${BASE:0:12})"
