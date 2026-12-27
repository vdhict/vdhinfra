#!/usr/bin/env bash
# G1 row a, step 6 (Argus C9, first half): re-write the scoped MinIO identities so their secrets are stored ENCRYPTED.
# MinIO rewrites identity files only when they are written; after the KMS restart they are still plaintext on the share.
# This re-runs the existing idempotent IAM jobs with the SAME secrets (hack/minio-iam/run.sh apply), which is a refresh and
# not a rotation. CHANGES THE CLUSTER (Job + ExternalSecret in storage, deleted by run.sh) and MinIO IAM state.
# HIGH RISK (auth): needs 25-after-restart PASS first, and a change record. Sets: forge (forge-pg, forge-volsync) and
# family-ai (family-ai-volsync). NOT touched: ha-twin-seed-r/-w and ha-twin-export-ro (belong to the ha-twin tenant, not
# ours to rewrite); they stay plaintext on the share and are listed as an open item in the report.
# The real ROTATION (new secret values, plaintext copies in NAS snapshots become dead) needs new 1Password items, which
# only Sander's hand can write: separate step, README section 'Open items'.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"; refuse_frozen
require_encrypted_chain
REPO=$(cd "$HERE/../.." && pwd); IAM_RUN=${IAM_RUN:-$REPO/hack/minio-iam/run.sh}; EV=${1:?write-once evidence file prefix, e.g. ops/evidence/chg-.../35-iam}
# The encrypted chain must exist before the identities are rewritten (Argus finding 8): the proof below reads it, and the
# order is 25 restart, commit 3, 40-chain, then this. A missing or unfinished first encrypted backup is a refusal.
ph=$(k -n devtools get backup.postgresql.cnpg.io forge-pg-enc1-first -o jsonpath='{.status.phase}' 2>/dev/null)
[ "$ph" = completed ] || { say "refuse: the encrypted chain does not exist yet (Backup forge-pg-enc1-first phase='$ph'); run 40-chain.sh first"; exit 2; }
for s in forge family-ai; do
  [ -e "$EV-$s.txt" ] && { say "refuse: $EV-$s.txt exists (write-once)"; exit 2; }
  ( cd "$REPO" && IAM_SET=$s "$IAM_RUN" apply "$EV-$s.txt" ) && pass "IAM set $s re-applied" || { fail "IAM set $s"; exit 1; }
done
python3 -I "$HERE/atrest.py" --prefix forge-backups/forge-pg/forge-pg-enc1 --max 5 --iam && pass "at-rest proof of the enc1 chain and IAM" || fail "at-rest proof failed (exit $?)"
say "RESULT: $FAILS failure(s) (expected plaintext identity files left: the 3 ha-twin users)"
[ "$FAILS" = 0 ]
