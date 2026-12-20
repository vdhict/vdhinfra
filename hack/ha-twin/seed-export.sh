#!/usr/bin/env bash
# HA twin seed, operator-run (design phase 1, no new credentials): export an
# allowlisted subset of live /config READ-ONLY with kubectl exec tar, sanitise it
# (hack/ha-twin/sanitize.py, fail closed), leave the sanitised tar in $OUT.
# The raw tar lives in a 0700 temp dir and is removed on exit. Prints counts only.
# Usage: seed-export.sh [OUT.tar]     (needs kubectl via mise, run on the Mini)
set -euo pipefail
OUT=${1:-$HOME/ha-twin-seed/seed-$(date -u +%Y%m%dT%H%M%SZ).tar}
HERE=$(cd "$(dirname "$0")" && pwd)
NS=home-automation
POD=$(kubectl -n "$NS" get pod -l app.kubernetes.io/name=home-assistant -o name | head -1)
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$(dirname "$OUT")"
STORAGE="core.entity_registry core.restore_state core.device_registry core.config_entries core.config core.area_registry core.label_registry core.category_registry core.floor_registry lovelace.dashboard_keuken lovelace.panel_maintenance lovelace.dashboard_tsv lovelace_resources lovelace_dashboards lovelace.dashboard_ruimtes lovelace.map energy person input_boolean input_text input_number input_datetime input_select input_button counter timer schedule tag"
kubectl -n "$NS" exec "$POD" -c app -- sh -c '
  cd /config
  L="automations.yaml configuration.yaml scenes.yaml scripts.yaml secrets.yaml"
  for d in packages blueprints themes www custom_components; do [ -d $d ] && L="$L $d"; done
  for f in '"$STORAGE"'; do [ -f .storage/$f ] && L="$L .storage/$f"; done
  tar cf - --exclude="*.bak*" --exclude="__pycache__" $L' > "$TMP/raw.tar"
python3 "$HERE/sanitize.py" "$TMP/raw.tar" "$OUT"
chmod 600 "$OUT"; ls -l "$OUT" | awk '{print "seed:", $5, "bytes"}'
