#!/usr/bin/env bash
# ha-twin seed bucket: expire objects after 7 days (design 2.4). Root, one container.
set -euo pipefail
export MC_CONFIG_DIR=/tmp/mc-ilm MC_NO_COLOR=1
trap 'rm -rf "$MC_CONFIG_DIR"' EXIT
mc alias set root "$MINIO_ENDPOINT" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc mb --ignore-existing root/ha-twin-seed >/dev/null
if mc ilm rule ls root/ha-twin-seed >/dev/null 2>&1; then
  echo "ILM: rule already present"
else
  mc ilm rule add --expire-days 7 root/ha-twin-seed >/dev/null
  mc ilm rule ls root/ha-twin-seed >/dev/null && echo "ILM: rule added (7 days)"
fi
