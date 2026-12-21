#!/bin/bash
# Init 1 (seed-reader key, GetObject/ListBucket on ha-twin-seed only): latest.tar to /work, plus its Last-Modified.
set -euo pipefail
export MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
trap 'rm -rf "$MC_CONFIG_DIR"' EXIT
mc alias set s "$MINIO_ENDPOINT" "$R_AK" "$R_SK" >/dev/null
# bash only: the mc image has no sed (canary 2026-12-21)
line=$(mc ls --json s/ha-twin-seed/latest.tar)
[[ $line =~ \"lastModified\":\"([^\"]*)\" ]] && echo "${BASH_REMATCH[1]}" > /work/seed.modified
[ -s /work/seed.modified ] || { echo "no lastModified for latest.tar"; exit 1; }
mc cat s/ha-twin-seed/latest.tar > /work/seed.tar
chmod 644 /work/seed.tar /work/seed.modified
echo "fetched latest.tar: $(wc -c < /work/seed.tar) bytes, modified $(cat /work/seed.modified)"
