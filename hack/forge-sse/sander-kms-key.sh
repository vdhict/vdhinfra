#!/bin/bash
# sander-kms-key.sh (G1 row a): SANDER runs this ONCE in his own terminal, on the laptop where `op` is signed in to
# vdhict.1password.com (Touch ID). Not in a model session: the key is born inside python and travels
# python -> op (stdin). It is never printed, never in argv, never in a model's context.
#
# It does the four things only your hand can do (agents never write to 1Password, AGR-003):
#   1. vault home-infra-kms        new vault that mypka-agents cannot read (Argus C2); granted to the Connect server
#   2. Connect token (read only)   scope home-infra-kms only, stored in vault home-infra, item op-connect-token-home-infra-kms
#   3. the MinIO key               item minio-kms-static in home-infra-kms, field MINIO_KMS_SECRET_KEY = forge-kms:<base64 32 bytes>
#   4. the OFFLINE second copy     --offline PATH (a USB stick or a folder you then store offline), optionally age-encrypted
# and then proves the copy matches by SHA-256 (8 hex prefix only; the same 8 hex are checked in the cluster by the team).
#
#   ./sander-kms-key.sh --dry-run                           show the plan, call nothing
#   ./sander-kms-key.sh --offline /Volumes/USB/minio-kms.key [--age-recipient age1...]
#   ./sander-kms-key.sh --verify-offline /Volumes/USB/minio-kms.key   later: prove the offline copy still equals 1Password
# Losing this key loses every SSE-encrypted forge back-up and MinIO's encrypted IAM. After the first MinIO restart with the
# key it can never be changed. The offline copy is the only thing that saves you if 1Password is gone: keep it off the NAS.
set -euo pipefail
umask 077
OP="${OP:-op}"; ACCOUNT="${OP_ACCOUNT:-vdhict.1password.com}"; PY="${PY:-/usr/bin/python3}"
KVAULT=home-infra-kms; KITEM=minio-kms-static; TVAULT=home-infra; TITEM=op-connect-token-home-infra-kms
MODE=run; OFFLINE=""; AGE=""
while [ $# -gt 0 ]; do case "$1" in
  --dry-run) MODE=dry ;;
  --offline) OFFLINE="${2:?path}"; shift ;;
  --age-recipient) AGE="${2:?age1... recipient}"; shift ;;
  --verify-offline) MODE=verify; OFFLINE="${2:?path}"; shift ;;
  *) echo "unknown option $1"; exit 2 ;;
esac; shift; done
h8() { "$PY" -I -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.buffer.read().rstrip(b"\n")).hexdigest()[:8])'; }

if [ "$MODE" = dry ]; then
  cat <<TXT
PLAN (nothing is called):
  op vault create $KVAULT (skipped if it exists); no other user or group is added
  op connect vault grant --server <the current Connect server, last vdhinfra-pq-*> --vault $KVAULT
  op connect token create kms-store-<date> --server <server> --vault $KVAULT,r  -> item $TITEM in $TVAULT (field credential)
  python makes forge-kms:<base64 of 32 random bytes> -> item $KITEM in $KVAULT (field MINIO_KMS_SECRET_KEY, concealed)
  offline copy: ${OFFLINE:-<give --offline PATH>}${AGE:+ (age-encrypted for $AGE)}
  prints: vault member names (mypka-agents must NOT be listed), the 8-hex hash of the key, MATCH/DIFFERENT for the offline copy
TXT
  exit 0
fi

"$OP" whoami --account "$ACCOUNT" >/dev/null 2>&1 || eval "$("$OP" signin --account "$ACCOUNT")"

if [ "$MODE" = verify ]; then
  [ -r "$OFFLINE" ] || { echo "cannot read $OFFLINE"; exit 1; }
  A=$("$OP" read "op://$KVAULT/$KITEM/MINIO_KMS_SECRET_KEY" --account "$ACCOUNT" | h8)
  if [[ "$OFFLINE" == *.age ]]; then echo "age-encrypted copy: decrypt with your age identity and compare the 8 hex yourself (1Password=$A)"; exit 0; fi
  B=$(h8 < "$OFFLINE")
  [ "$A" = "$B" ] && echo "MATCH 1Password=$A offline=$B" || { echo "DIFFERENT 1Password=$A offline=$B"; exit 1; }
  exit 0
fi

[ -n "$OFFLINE" ] || { echo "give --offline PATH (the offline second copy is part of this step)"; exit 2; }
if "$OP" item get "$KITEM" --vault "$KVAULT" --account "$ACCOUNT" >/dev/null 2>&1; then
  echo "item $KITEM already exists in $KVAULT; NOT overwritten (a second key would orphan everything)"; exit 3
fi
SERVER=$("$OP" connect server list --account "$ACCOUNT" | awk 'NR>1 {print $2}' | grep '^vdhinfra-pq-' | tail -n 1 || true)
[ -n "$SERVER" ] || { echo "no Connect server named vdhinfra-pq-* found; stop"; exit 1; }
echo "Connect server: $SERVER"

"$OP" vault get "$KVAULT" --account "$ACCOUNT" >/dev/null 2>&1 || "$OP" vault create "$KVAULT" --account "$ACCOUNT" >/dev/null
"$OP" connect vault grant --server "$SERVER" --vault "$KVAULT" --account "$ACCOUNT" >/dev/null 2>&1 || echo "(grant: already granted or not needed)"
echo "vault $KVAULT members (names only; mypka-agents must not be here):"
"$OP" vault user list "$KVAULT" --account "$ACCOUNT" 2>/dev/null | awk 'NR>1 {print "  " $2}' || true

TOK=$("$OP" connect token create "kms-store-$(date +%Y%m%d)" --server "$SERVER" --vault "$KVAULT,r" --account "$ACCOUNT" < /dev/null)
printf '%s' "$TOK" | "$PY" -I -c '
import json, sys
print(json.dumps({"title": sys.argv[1], "category": "API_CREDENTIAL",
  "fields": [{"id": "credential", "type": "CONCEALED", "label": "credential", "value": sys.stdin.read().strip()},
             {"id": "notesPlain", "type": "STRING", "purpose": "NOTES",
              "value": "Read-only Connect token, vault home-infra-kms only. Used by ClusterSecretStore onepassword-kms (G1 row a)."}]}))' "$TITEM" |
  "$OP" item create --vault "$TVAULT" --account "$ACCOUNT" - >/dev/null
unset TOK

K=$("$PY" -I -c 'import base64,os;print("forge-kms:" + base64.b64encode(os.urandom(32)).decode(), end="")')
printf '%s' "$K" | "$PY" -I -c '
import json, sys
print(json.dumps({"title": sys.argv[1], "category": "API_CREDENTIAL",
  "fields": [{"id": "MINIO_KMS_SECRET_KEY", "type": "CONCEALED", "label": "MINIO_KMS_SECRET_KEY", "value": sys.stdin.read()},
             {"id": "notesPlain", "type": "STRING", "purpose": "NOTES",
              "value": "MinIO static KMS key (SSE-S3). NEVER change or delete: every SSE object and the MinIO IAM depend on it. Offline copy exists (Sander). G1 row a."}]}))' "$KITEM" |
  "$OP" item create --vault "$KVAULT" --account "$ACCOUNT" - >/dev/null

if [ -n "$AGE" ]; then printf '%s' "$K" | age -r "$AGE" -o "$OFFLINE.age"; echo "offline copy (age-encrypted): $OFFLINE.age"
else printf '%s' "$K" > "$OFFLINE"; chmod 600 "$OFFLINE" 2>/dev/null || true; echo "offline copy written: $OFFLINE ($(wc -c < "$OFFLINE" | tr -d ' ') bytes)"; fi
A=$("$OP" read "op://$KVAULT/$KITEM/MINIO_KMS_SECRET_KEY" --account "$ACCOUNT" | h8)
B=$(printf '%s' "$K" | h8); unset K
[ "$A" = "$B" ] && echo "MATCH  1Password=$A  offline-source=$B" || { echo "DIFFERENT 1Password=$A source=$B: STOP"; exit 1; }
echo "KEY SHA8: $A"
echo "Now: store the offline copy OFF the NAS and off the Mini. Then tell Larry: 'kms-sleutel staat klaar, sha8 $A'. (The 8 hex are not secret.)"
