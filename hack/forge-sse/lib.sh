#!/usr/bin/env bash
# Shared helpers for hack/forge-sse (G1 row a, MinIO SSE-S3 with a static key). Sourced, never run.
# Rules: never print a secret; hashes are SHA-256 prefixes of 8 hex chars, counts, names, exit codes only.
# KUBECTL can be pointed at a fake for the offline tests (test/run.sh).
KUBECTL="${KUBECTL:-kubectl}"
NS_MINIO="${NS_MINIO:-storage}"
export PINNED_MINIO_REF='quay.io/minio/minio:RELEASE.2024-09-09T16-59-28Z@sha256:1ca1b68b0d8bff8eda22e11eafb9243d65b143e4c3e3f63bcf412c5df8464125'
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
