#!/usr/bin/env bash
# Set battery.runtime.low on the BR900GI via upsrw and read it back (chg-2026-10-14-001).
# Only this one variable is allowed. Password decrypted from SOPS into a variable, never printed.
# Usage: hack/ops/ups-set-runtime-low-20261014.sh <seconds>
set -euo pipefail
val="${1:?seconds}"
case "$val" in ''|*[!0-9]*) echo "not an integer" >&2; exit 2 ;; esac
[ "$val" -ge 30 ] && [ "$val" -le 600 ] || { echo "out of range 30-600" >&2; exit 2; }
repo=/Users/sheijden/Code/homelab-migration/vdhinfra
tmp="${TMPDIR:-/tmp}/nut-users-chg-2026-10-14-001.sops.yaml"
git -C "$repo" show origin/main:kubernetes/main/apps/observability/network-ups-tools/app/secret.sops.yaml > "$tmp"
pw=$(SOPS_AGE_KEY_FILE=/Users/sheijden/Code/homelab-migration/config/age.key \
  sops --decrypt --input-type yaml --output-type yaml --extract '["stringData"]["upsd.users"]' "$tmp" \
  | awk '$1=="password" {print $3; exit}')
[ -n "$pw" ] || { echo "no password decrypted" >&2; exit 3; }
pod=$(kubectl -n observability get pod -l app.kubernetes.io/name=network-ups-tools \
  --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')
echo "$(date -u +%FT%TZ) before: battery.runtime.low=$(kubectl -n observability exec "$pod" -- upsc kubernetes@localhost battery.runtime.low 2>/dev/null)"
kubectl -n observability exec "$pod" -- upsrw -s "battery.runtime.low=$val" -u admin -p "$pw" kubernetes@localhost 2>&1 | grep -v 'Init SSL'
sleep 8
echo "$(date -u +%FT%TZ) after:  battery.runtime.low=$(kubectl -n observability exec "$pod" -- upsc kubernetes@localhost battery.runtime.low 2>/dev/null) ups.status=$(kubectl -n observability exec "$pod" -- upsc kubernetes@localhost ups.status 2>/dev/null)"
