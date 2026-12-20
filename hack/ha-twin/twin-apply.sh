#!/usr/bin/env bash
# Apply one config-file change to the TWIN only, gate it, and stamp a pass for the live-gate (design step 6).
# Usage: twin-apply.sh REL_PATH LOCAL_FILE     e.g. twin-apply.sh automations.yaml /tmp/new-automations.yaml
# Never touches live HA: live is only read (kubectl exec sha256sum) to record the base hash.
# On TWIN PASS writes ~/.ha-twin/pass/<sha256 of LOCAL_FILE>.json (rel, base_live_sha, time).
set -euo pipefail
REL=${1:?relative path under /config}; LOCAL=${2:?local file}
case "$REL" in /*|*..*|.storage/auth*|secrets.yaml) echo "refused path: $REL" >&2; exit 2;; esac
[ -f "$LOCAL" ] || { echo "no such file" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
NEW=$(sha256sum "$LOCAL" | cut -d' ' -f1)
BASE=$(kubectl -n home-automation exec deploy/home-assistant -- sha256sum "/config/$REL" 2>/dev/null | cut -d' ' -f1 || true)
[ -n "$BASE" ] || { echo "live base hash unreadable (new file?): base recorded empty" >&2; }
kubectl -n ha-twin exec -i deploy/ha-twin -- sh -c 'cat > "/config/$0.new" && mv "/config/$0.new" "/config/$0"' "$REL" < "$LOCAL"
kubectl -n ha-twin rollout restart deploy/ha-twin >/dev/null
kubectl -n ha-twin rollout status deploy/ha-twin --timeout=300s >/dev/null
for i in $(seq 1 6); do bash "$HERE/twin-check.sh" >/tmp/twin-apply.$$ 2>&1 && ok=1 && break || ok=0; sleep 10; done
tail -4 /tmp/twin-apply.$$; rm -f /tmp/twin-apply.$$
[ "$ok" = 1 ] || { echo "TWIN FAIL: nothing stamped; live untouched"; exit 1; }
mkdir -p ~/.ha-twin/pass; chmod 700 ~/.ha-twin/pass
printf '{"rel":"%s","new_sha":"%s","base_live_sha":"%s","time":%s}\n' "$REL" "$NEW" "$BASE" "$(date +%s)" > ~/.ha-twin/pass/$NEW.json
echo "PASS stamped $NEW (base ${BASE:0:12})"
