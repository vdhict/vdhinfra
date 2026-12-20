#!/bin/bash
# forge-key-escrow.sh (tsk-2026-12-20-988): second on-site copy of the forge key material.
# Bundles the forge private keys and the PR token (never printed), encrypts them in a pipe to the post-quantum
# age recipient of the Talos backups (age1pq; the private half is not on this machine nor on the destination),
# copies the ciphertext to the Studio, verifies the hash there, prunes old copies, writes health.json for pka-alert.
# AGR-043: no off-site copy, so the target is a second machine in the house. No plaintext touches disk.
# Restore: age -d -i <age.key> forge-keys-<stamp>.tar.age | tar -xf - -C <scratch>   (private key from 1Password / vdhnblin01).
set -euo pipefail
umask 077
export PATH=/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
export COPYFILE_DISABLE=1
H="${HOME:?}"
RECIP="$H/Code/homelab-migration/config/talos-backups/RECIPIENT.age-pub"
STATE="$H/.local/state/pka-forge-key-escrow"
DEST_HOST="studio-host"
DEST_DIR="pka-key-escrow"
KEEP=14
mkdir -p "$STATE"; chmod 700 "$STATE"
HEALTH="$STATE/health.json"
NOW="$(date +%Y-%m-%dT%H:%M:%S%z | sed 's/\(..\)$/:\1/')"
prev_fail=0; prev_ok=""
if [ -f "$HEALTH" ]; then
  prev_fail="$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(int(d.get("consecutive_failures",0)))' "$HEALTH" 2>/dev/null || echo 0)"
  prev_ok="$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("last_success") or "")' "$HEALTH" 2>/dev/null || true)"
fi
TMP="$STATE/bundle.part"; LIST="$STATE/list.part"
write_health() { # result files bytes sha
  python3 -I - "$HEALTH" "$NOW" "$1" "$prev_fail" "$prev_ok" "${2:-0}" "${3:-0}" "${4:-}" <<'PY'
import json,sys,os
p,now,res,pf,po,files,size,sha=sys.argv[1:9]
ok=res=="ok"
d={"last_run":now,"last_result":res,"last_success":now if ok else (po or None),
   "consecutive_failures":0 if ok else int(pf)+1,"files":int(files),"bytes":int(size),"age_sha256":sha}
open(p+".new","w").write(json.dumps(d,indent=2)+"\n"); os.replace(p+".new",p)
PY
}
fail() { rm -f "$TMP" "$LIST"; write_health "fail: $1"; echo "forge-key-escrow: FAIL $1" >&2; exit 1; }

head -c 7 "$RECIP" 2>/dev/null | grep -q '^age1pq1' || fail "recipient is not an age1pq key"
R="$(grep -o 'age1pq1[a-z0-9]*' "$RECIP" | head -1)"; [ "${#R}" -eq 1959 ] || fail "recipient length"
: > "$LIST"
{ find "$H/.ssh" -maxdepth 1 -type f \( -name 'forge-*' -o -name 'forge_*' -o -name 'mypka-bot_ed25519' \) ! -name '*.pub' ! -name '*known_hosts*';
  find "$H/.config/pka-forge" -maxdepth 1 -type f 2>/dev/null; } | sed "s#^$H/##" | sort > "$LIST"
N="$(wc -l < "$LIST" | tr -d ' ')"; [ "$N" -ge 5 ] || fail "only $N key files found"
tar -cf - -C "$H" -T "$LIST" | age -r "$R" -o "$TMP" || fail "encrypt"
SZ="$(wc -c < "$TMP" | tr -d ' ')"; [ "$SZ" -gt 1000 ] || fail "ciphertext too small"
SHA="$(shasum -a 256 "$TMP" | cut -d' ' -f1)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"; NAME="forge-keys-$STAMP.tar.age"
ssh -o BatchMode=yes -o ConnectTimeout=15 "$DEST_HOST" "mkdir -p -m 700 $DEST_DIR" || fail "dest dir"
scp -q -o BatchMode=yes -o ConnectTimeout=15 "$TMP" "$DEST_HOST:$DEST_DIR/$NAME.part" || fail "copy"
RSHA="$(ssh -o BatchMode=yes "$DEST_HOST" "shasum -a 256 $DEST_DIR/$NAME.part" | cut -d' ' -f1)"
[ "$RSHA" = "$SHA" ] || { ssh "$DEST_HOST" "rm -f $DEST_DIR/$NAME.part" || true; fail "remote hash differs"; }
ssh -o BatchMode=yes "$DEST_HOST" "chmod 600 $DEST_DIR/$NAME.part && mv $DEST_DIR/$NAME.part $DEST_DIR/$NAME && cd $DEST_DIR && ls -1t forge-keys-*.tar.age | tail -n +$((KEEP+1)) | xargs -I{} rm -f -- {}" || fail "finalize"
rm -f "$TMP" "$LIST"
write_health ok "$N" "$SZ" "$SHA"
echo "forge-key-escrow: ok files=$N bytes=$SZ name=$NAME"
