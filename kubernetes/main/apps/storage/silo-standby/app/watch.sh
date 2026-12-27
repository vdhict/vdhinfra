#!/bin/bash
# Continuous copy of the WAL buckets, Silo to old MinIO (runbook, Standby copy). Never --remove. When one mirror stops,
# the script ends and the kubelet restarts the container; a mirror that hangs is found by SiloMirrorLagging.
set -u
export MC_CONFIG_DIR="${STATE}/mc-watch" MC_NO_COLOR=1
printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set src "$SOURCE" >/dev/null || exit 1
printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set dst "$DESTINATION" >/dev/null || exit 1
trap 'kill $(jobs -p) 2>/dev/null; exit 0' TERM INT
pids=()
for bucket in $BUCKETS; do
  mc mirror --quiet --watch --preserve --overwrite "src/$bucket" "dst/$bucket" >/dev/null &
  pids+=($!)
done
[ "${#pids[@]}" -gt 0 ] || exit 1
# Poll: ends as soon as one of them is gone.
while :; do
  for pid in "${pids[@]}"; do
    kill -0 "$pid" 2>/dev/null || { echo "watch: a mirror stopped"; kill $(jobs -p) 2>/dev/null; exit 1; }
  done
  sleep "${POLL:-1}"
done
