#!/usr/bin/env bash
# G1 row a, step 4 (CHANGES THE CLUSTER: one Job in storage, deleted afterwards; changes MinIO bucket metadata of
# forge-backups only). Run AFTER 25-after-restart verified the KMS. Rollback: `30-bucket-encrypt.sh clear`.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"; refuse_frozen
MODE=${1:-set}
J=forge-sse-bucket-encrypt
# Argus finding 4: the bucket default may only come AFTER commit 3 and the first encrypted base backup. From the default on,
# every new object in forge-backups is encrypted, so rolling back commit 2 (MinIO without the key) is no longer safe.
if [ "$MODE" != clear ]; then
  require_encrypted_chain
  ph=$(k -n devtools get backup.postgresql.cnpg.io forge-pg-enc1-first -o jsonpath='{.status.phase}' 2>/dev/null)
  [ "$ph" = completed ] || { say "refuse: set the bucket default only after commit 3 and 40-chain.sh (Backup forge-pg-enc1-first phase='$ph')"; exit 2; }
fi
if [ "$MODE" = clear ]; then
  sed -e 's|{name: MODE, value: "set"}|{name: MODE, value: "clear"}|' "$HERE/30-bucket-encrypt-job.yaml" | k apply -f - >/dev/null
else
  k apply -f "$HERE/30-bucket-encrypt-job.yaml" >/dev/null
fi
trap 'k -n storage delete job '"$J"' --ignore-not-found >/dev/null 2>&1' EXIT
for _ in $(seq 60); do s=$(k -n storage get job $J -o jsonpath='{.status.succeeded}/{.status.failed}'); case "$s" in 1/*|*/1) break;; esac; sleep 3; done
k -n storage logs job/$J 2>&1 | grep -E '^(KMS_STATUS|SET|INFO|OTHER_BUCKET)'
[ "$(k -n storage get job $J -o jsonpath='{.status.succeeded}')" = 1 ] && say "RESULT: PASS" || { say "RESULT: FAIL"; exit 1; }
