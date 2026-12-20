#!/bin/bash
# Container 3 (writer key, PutObject on ha-twin-seed/* only): seed-<ts>.tar plus latest.tar.
set -euo pipefail
export MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
trap 'rm -rf "$MC_CONFIG_DIR"' EXIT
mc alias set s "$MINIO_ENDPOINT" "$W_ACCESS_KEY" "$W_SECRET_KEY" >/dev/null
TS=$(date -u +%Y%m%dT%H%M%SZ)
mc cp /work/seed.tar "s/ha-twin-seed/seed-$TS.tar" >/dev/null
mc cp /work/seed.tar "s/ha-twin-seed/latest.tar" >/dev/null
echo "uploaded seed-$TS.tar and latest.tar"
