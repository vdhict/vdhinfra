#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Prove the scoped cnpg-postgres16 identity is SUFFICIENT for barman-cloud
# (Argus B3, inc-2026-09-20-002). barman's connectivity test does HeadBucket,
# which MinIO authorises as s3:ListBucket WITHOUT an s3:prefix - exactly what a
# prefix-conditioned policy may deny. Runs the barman-cloud binaries of the
# CNPG operand image itself, read-only: list the backups in the real archive.
#
# env: AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY (scoped only), MINIO_ENDPOINT,
#      BARMAN_DEST (s3://cnpg-backups/postgres16), BARMAN_SERVER (postgres16)
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
MINIO_ENDPOINT="${MINIO_ENDPOINT:-http://minio.storage.svc.cluster.local:9000}"
if [ -n "${MINIO_ROOT_USER:-}${MINIO_ROOT_PASSWORD:-}" ]; then
  echo "FATAL: root credentials visible - test would prove nothing"; exit 2; fi
[ -n "${AWS_ACCESS_KEY_ID:-}" ] && [ -n "${AWS_SECRET_ACCESS_KEY:-}" ] || { echo "FATAL: scoped creds empty"; exit 2; }
if [ -e "${ROOT_MC_DIR:-/tmp/mc-apply}" ]; then echo "FATAL: root-isolation: root mc dir visible"; exit 2; fi
echo "identity=$AWS_ACCESS_KEY_ID dest=$BARMAN_DEST server=$BARMAN_SERVER"
rc=0
out=$(barman-cloud-backup-list --endpoint-url "$MINIO_ENDPOINT" "$BARMAN_DEST" "$BARMAN_SERVER" 2>&1) || rc=$?
out="${out//"${AWS_SECRET_ACCESS_KEY}"/<redacted>}"
printf '%s\n' "$out" | tail -n 12 | while IFS= read -r l; do echo "    $l"; done
n=$(printf '%s\n' "$out" | grep -c -E '^[0-9]{8}T[0-9]{6}' || true)
if [ "$rc" -eq 0 ] && [ "$n" -gt 0 ]; then
  echo "PASS[B1-backup-list] rc=0, $n backups listed"; echo "VERDICT barman identity=$AWS_ACCESS_KEY_ID pass=1 fail=0"; exit 0
fi
echo "FAIL[B1-backup-list] rc=$rc backups=$n (HeadBucket denied? see design 'policy variant B')"
echo "VERDICT barman identity=$AWS_ACCESS_KEY_ID pass=0 fail=1"; exit 1
