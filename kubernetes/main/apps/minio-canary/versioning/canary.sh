#!/usr/bin/env bash
# Positive control for versioning-check.sh against a throwaway MinIO in this pod.
# Expected: plain off/off, ver on/off, lock on/on, susp suspended/off; a wrong key gives UNKNOWN and exit 1.
set -u -o pipefail
export MC_CONFIG_DIR=/mc/setup
result() { printf '%s\n' "$1" >/dev/termination-log; }

ready=0
for _ in $(seq 1 60); do
  if printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set c "$MINIO_ENDPOINT" >/dev/null 2>&1; then ready=1; break; fi
  sleep 2
done
[ "$ready" = 1 ] || { result "CANARY=FAIL step=server"; exit 1; }

{
  mc mb c/plain c/ver c/susp &&
  mc mb --with-lock c/lock &&
  mc version enable c/ver &&
  mc retention set --default GOVERNANCE 1d c/lock &&
  mc version enable c/susp &&
  echo a | mc pipe c/susp/o && echo b | mc pipe c/susp/o && mc rm c/susp/o &&
  mc version suspend c/susp
} >/dev/null 2>&1 || { result "CANARY=FAIL step=setup"; exit 1; }

RESULT_FILE=/mc/good MC_CONFIG_DIR=/mc/good-config bash /scripts/versioning-check.sh
good_rc=$?
RESULT_FILE=/mc/bad MC_CONFIG_DIR=/mc/bad-config MINIO_ROOT_PASSWORD=wrong-canary-password-0002 \
  bash /scripts/versioning-check.sh
bad_rc=$?

good=$(cat /mc/good 2>/dev/null)
bad=$(cat /mc/bad 2>/dev/null)
pass=PASS
[ "$good_rc" = 0 ] || pass=FAIL
[ "$bad_rc" = 1 ] || pass=FAIL
for want in "buckets=4" "plain versioning=off objectlock=off" "ver versioning=on objectlock=off" \
  "lock versioning=on objectlock=on(GOVERNANCE," "susp versioning=suspended objectlock=off noncurrent=2 deletemarkers=1" \
  "RESULT=OK"; do
  [[ $good == *"$want"* ]] || pass=FAIL
done
[[ $bad == *"RESULT=UNKNOWN"* ]] || pass=FAIL
[[ $bad == *versioning=* ]] && pass=FAIL

result "CANARY=$pass good_rc=$good_rc bad_rc=$bad_rc
[good]
$good
[wrong-key]
$bad"
[ "$pass" = PASS ]
