#!/usr/bin/env bash
# Container 1 (the only one with the restic read key and password): restore the
# allowlisted paths of the latest hourly VolSync snapshot into /work/restore.
# Never backups/, tts/, logs, *.db. Doubles as a nightly proof that the HA backup restores.
set -euo pipefail
export RESTIC_REPOSITORY="s3:${MINIO_ENDPOINT}/volsync/home-assistant" HOME=/tmp
export AWS_ACCESS_KEY_ID=$RO_ACCESS_KEY AWS_SECRET_ACCESS_KEY=$RO_SECRET_KEY
STORAGE="core.entity_registry core.restore_state core.device_registry core.config_entries core.config core.area_registry core.label_registry core.category_registry core.floor_registry lovelace.dashboard_keuken lovelace.panel_maintenance lovelace.dashboard_tsv lovelace_resources lovelace_dashboards lovelace.dashboard_ruimtes lovelace.map energy person input_boolean input_text input_number input_datetime input_select input_button counter timer schedule tag"
inc=()
for f in automations.yaml configuration.yaml scenes.yaml scripts.yaml secrets.yaml packages blueprints themes www custom_components; do inc+=(--include "/$f"); done
for f in $STORAGE; do inc+=(--include "/.storage/$f"); done
restic snapshots latest --no-lock --compact | tail -3
restic restore latest:/data --no-lock --target /work/restore "${inc[@]}" --exclude '*.bak*' --exclude '__pycache__' 2>&1 | tail -3
echo "restored files: $(find /work/restore -type f | wc -l)"
