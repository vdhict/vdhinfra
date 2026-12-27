#!/usr/bin/env bash
# Shared helpers for hack/forge-sse (G1 row a, MinIO SSE-S3 with a static key). Sourced, never run.
# Rules: never print a secret; hashes are SHA-256 prefixes of 8 hex chars, counts, names, exit codes only.
# KUBECTL can be pointed at a fake for the offline tests (test/run.sh).
KUBECTL="${KUBECTL:-kubectl}"
NS_MINIO="${NS_MINIO:-storage}"
export PINNED_MINIO_REF='docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e238f95c277084ff4ea3d1767cda5cd53739d1405d86f5bb6cfa5022d8f'
k() { "$KUBECTL" "$@"; }
say() { printf '%s\n' "$*"; }
pass() { say "PASS  $*"; }
fail() { say "FAIL  $*"; FAILS=$((FAILS + 1)); }
FAILS=0
sha8() { sha256sum | cut -c1-8; }
# The cluster is frozen 01:00-08:00 (Europe/Amsterdam). Cluster-changing scripts run only 08:00-22:59 unless forced for tests.
refuse_frozen() {
  [ "${FORGE_SSE_ANY_TIME:-}" = yes ] && return 0
  local h; h=$(TZ=Europe/Amsterdam date +%H)
  if [ "$((10#$h))" -lt 8 ] || [ "$((10#$h))" -ge 23 ]; then
    say "STOP: outside the change window 08:00-22:59 Europe/Amsterdam (cluster frozen 01:00-08:00; no change after 23:00)"
    exit 3
  fi
}
# sha8 of the KMS key as held in Secret storage/minio-kms (the value is decoded in a pipe, never printed)
secret_key_sha8() {
  k -n "$NS_MINIO" get secret minio-kms -o jsonpath='{.data.MINIO_KMS_SECRET_KEY}' 2>/dev/null | base64 -d 2>/dev/null | tr -d '\n' | sha8
}
# shape check on the same value: "<name>:<base64 of exactly 32 bytes>"; prints OK or BAD, never the value
secret_key_shape() {
  k -n "$NS_MINIO" get secret minio-kms -o jsonpath='{.data.MINIO_KMS_SECRET_KEY}' 2>/dev/null | base64 -d 2>/dev/null |
    python3 -I -c '
import base64, re, sys
v = sys.stdin.read().strip()
m = re.fullmatch(r"([A-Za-z0-9_-]{1,64}):([A-Za-z0-9+/]+={0,2})", v)
try:
    ok = bool(m) and len(base64.b64decode(m.group(2), validate=True)) == 32
except Exception:
    ok = False
print("OK" if ok else "BAD")'
}

# Check the active WAL archiver and its referenced ObjectStore before acting on enc1.
require_encrypted_chain() {
  k -n devtools get cluster.postgresql.cnpg.io forge-pg -o json |
    jq -e 'any(.spec.plugins[]; .name == "barman-cloud.cloudnative-pg.io"
      and .isWALArchiver == true and .parameters.barmanObjectName == "forge-pg"
      and .parameters.serverName == "forge-pg-enc1")' >/dev/null ||
    { fail "expected forge-pg WAL plugin with serverName forge-pg-enc1"; exit 1; }
  k -n devtools get objectstore.barmancloud.cnpg.io forge-pg -o json |
    jq -e '.spec.configuration | .destinationPath == "s3://forge-backups/forge-pg"
      and .wal.encryption == "AES256" and .data.encryption == "AES256"' >/dev/null ||
    { fail "expected forge-pg ObjectStore with AES256 for WAL and data"; exit 1; }
  pass "forge-pg-enc1 plugin and ObjectStore encryption"
}
