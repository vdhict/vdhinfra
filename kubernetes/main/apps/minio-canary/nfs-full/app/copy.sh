# Runbook "Cut over to Silo": same buckets and encryption on Silo, then mc mirror from old MinIO.
set -eu
export MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
mc alias set a http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc alias set b http://127.0.0.1:9100 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
for x in base enc plain; do mc mb "b/$x" >/dev/null; done
mc encrypt set sse-s3 b/enc >/dev/null
for x in base enc plain; do
  t0=$SECONDS; mc mirror --quiet --preserve --overwrite "a/$x" "b/$x" >/dev/null
  echo "copy $x seconds=$((SECONDS - t0))" | tee -a /work/result
done
