#!/usr/bin/env bash
# chg-2026-11-22-001 (wq-067): remove the HA pre-upgrade safety copies (data minimisation).
# Dry run by default. --apply deletes exactly the three named files + one VolumeSnapshot.
set -euo pipefail
NS=home-automation
FILES=(
  core.config_entries.pre-chg-2026-11-22-001
  core.device_registry.pre-chg-2026-11-22-001
  core.entity_registry.pre-chg-2026-11-22-001
)
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1
ex() { kubectl -n "$NS" exec deploy/home-assistant -c app -- "$@"; }

echo "== files found =="
ex ls -la /config/.storage/ | grep 'pre-chg-2026-11-22-001' || true
echo "== snapshot =="
kubectl -n "$NS" get volumesnapshot ha-config-pre-2611-20261122t002252z
[[ $APPLY -eq 1 ]] || { echo "dry run; use --apply"; exit 0; }

for f in "${FILES[@]}"; do
  case "$f" in
    core.config_entries.pre-chg-2026-11-22-001) ex rm -- /config/.storage/core.config_entries.pre-chg-2026-11-22-001 ;;
    core.device_registry.pre-chg-2026-11-22-001) ex rm -- /config/.storage/core.device_registry.pre-chg-2026-11-22-001 ;;
    core.entity_registry.pre-chg-2026-11-22-001) ex rm -- /config/.storage/core.entity_registry.pre-chg-2026-11-22-001 ;;
    *) echo "refusing $f"; exit 1 ;;
  esac
  echo "removed $f"
done
kubectl -n "$NS" delete volumesnapshot ha-config-pre-2611-20261122t002252z
