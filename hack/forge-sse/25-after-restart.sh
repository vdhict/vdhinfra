#!/usr/bin/env bash
# G1 row a, step 3 post-check, run right after Flux restarted MinIO with the KMS key (commit 2). READ-ONLY.
#   25-after-restart.sh BASELINE_FILE      BASELINE_FILE was written BEFORE the restart by `cfgbaseline.py before FILE`
# Exit 0 = all PASS. A FAIL on the config comparison does not stop service but changes the rollback note to
# "not reversible without the key" (Argus C6): say so in the change log.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"
BASE=${1:?baseline file from cfgbaseline.py before}
k -n "$NS_MINIO" rollout status deploy/minio --timeout=180s >/dev/null 2>&1 && pass "MinIO rollout complete" || fail "MinIO rollout not complete"
rc=$(k -n "$NS_MINIO" get pods -l app.kubernetes.io/name=minio -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}')
[ "$rc" = 0 ] && pass "MinIO restartCount 0" || fail "MinIO restartCount=$rc"
envs=$(k -n "$NS_MINIO" get deploy minio -o jsonpath='{range .spec.template.spec.containers[0].env[*]}{.name}{"\n"}{end}')
printf '%s\n' "$envs" | grep -qx MINIO_KMS_SECRET_KEY_FILE && pass "env MINIO_KMS_SECRET_KEY_FILE set (name only read)" || fail "MINIO_KMS_SECRET_KEY_FILE missing"
printf '%s\n' "$envs" | grep -qx MINIO_KMS_SECRET_KEY && fail "MINIO_KMS_SECRET_KEY is set as ENV (must be a file, never env)" || pass "key is not in the environment"
perm=$(k -n "$NS_MINIO" exec deploy/minio -- sh -c 'ls -l /kms/MINIO_KMS_SECRET_KEY 2>&1 | cut -c1-10')
say "INFO  /kms file mode: $perm"
nl=$(k -n "$NS_MINIO" logs deploy/minio --since=10m 2>&1 | grep -c -i -E 'kms')
say "INFO  MinIO log lines mentioning KMS since restart: $nl (names/counts only)"
err=$(k -n "$NS_MINIO" logs deploy/minio --since=10m 2>&1 | grep -c -i -E 'error|fatal|panic')
[ "$err" = 0 ] && pass "no error/fatal/panic lines in the MinIO log since restart" || fail "$err error/fatal/panic line(s) in the MinIO log"
python3 -I "$HERE/cfgbaseline.py" after "$BASE" && pass "config and IAM files identical to the baseline (not rewritten: rollback still safe)" || fail "config/IAM changed on start: rollback note becomes NOT REVERSIBLE without the key"
for c in "devtools forge-pg" "database postgres16"; do set -- $c
  a=$(k -n "$1" get cluster.postgresql.cnpg.io "$2" -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')
  [ "$a" = True ] && pass "$2 ContinuousArchiving=True" || fail "$2 ContinuousArchiving=$a"
done
say "INFO  consumers: ReplicationSources with lastSyncTime after the restart are counted by 25-after-restart.sh via the next hourly syncs; re-run 00-preflight.sh chain in 70 minutes: all ReplicationSources must show a sync newer than the restart."
say "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]
