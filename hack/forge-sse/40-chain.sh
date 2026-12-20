#!/usr/bin/env bash
# G1 row a, step 5 (commit 3 merged and Flux applied: forge-pg barmanObjectStore serverName forge-pg-enc1 + encryption
# AES256 for wal and data). CHANGES THE CLUSTER: creates one on-demand Backup CR. Rollback: see 90-rollback.sh.
#   40-chain.sh            wait for the spec, take the first encrypted base backup, prove it
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"; refuse_frozen
sn=$(k -n devtools get cluster.postgresql.cnpg.io forge-pg -o jsonpath='{.spec.backup.barmanObjectStore.serverName}')
we=$(k -n devtools get cluster.postgresql.cnpg.io forge-pg -o jsonpath='{.spec.backup.barmanObjectStore.wal.encryption}')
de=$(k -n devtools get cluster.postgresql.cnpg.io forge-pg -o jsonpath='{.spec.backup.barmanObjectStore.data.encryption}')
[ "$sn" = forge-pg-enc1 ] && [ "$we" = AES256 ] && [ "$de" = AES256 ] && pass "live spec: serverName forge-pg-enc1, wal+data AES256" || { fail "live spec not applied yet (serverName='$sn' wal='$we' data='$de')"; exit 1; }
NAME=forge-pg-enc1-first
k -n devtools get backup.postgresql.cnpg.io $NAME >/dev/null 2>&1 && { say "refuse: Backup $NAME exists"; exit 2; }
k apply -f - >/dev/null <<YAML
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata: {name: $NAME, namespace: devtools}
spec:
  method: barmanObjectStore
  cluster: {name: forge-pg}
YAML
for _ in $(seq 120); do ph=$(k -n devtools get backup.postgresql.cnpg.io $NAME -o jsonpath='{.status.phase}'); case "$ph" in completed|failed) break;; esac; sleep 5; done
[ "$ph" = completed ] && pass "first encrypted base backup completed" || { fail "backup phase=$ph"; exit 1; }
a=$(k -n devtools get cluster.postgresql.cnpg.io forge-pg -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')
[ "$a" = True ] && pass "ContinuousArchiving=True on the new chain" || fail "ContinuousArchiving=$a"
python3 -I "$HERE/atrest.py" --prefix forge-backups/forge-pg/forge-pg-enc1 --control forge-backups/forge-pg/forge-pg --max 40 && pass "at-rest proof (control valid, target sealed)" || fail "at-rest proof"
say "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]
