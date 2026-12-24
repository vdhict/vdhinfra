#!/bin/bash
# Hourly full copy Silo to old MinIO (runbook, Standby copy). Never --remove. One loop, so never two passes at once.
# A pass is clean when the bucket list is not empty and every mirror exits 0 without an error line; only then its end
# time goes to $STATE/last-clean (read by marker.py).
set -u
export MC_CONFIG_DIR="${STATE}/mc-pass" MC_NO_COLOR=1
printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set src "$SOURCE" >/dev/null || exit 1
printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set dst "$DESTINATION" >/dev/null || exit 1
while :; do
  clean=1 count=0
  if list=$(mc ls src); then
    while read -r line; do
      [ -n "$line" ] || continue
      bucket=${line##* }; bucket=${bucket%/}; count=$((count + 1))
      if ! errors=$(mc mirror --quiet --preserve --overwrite "src/$bucket" "dst/$bucket" 2>&1 >/dev/null) ||
         [[ $errors == *"<ERROR>"* ]]; then
        clean=0
        echo "pass: $bucket not clean"
      fi
    done <<<"$list"
  else
    clean=0
  fi
  if [ "$clean" = 1 ] && [ "$count" -gt 0 ]; then
    date +%s >"$STATE/last-clean.new" && mv "$STATE/last-clean.new" "$STATE/last-clean"
    echo "pass: clean, $count buckets"
  else
    echo "pass: NOT clean, $count buckets"
  fi
  [ -z "${ONCE:-}" ] || break
  sleep 3600
done
