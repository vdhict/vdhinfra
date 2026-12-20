#!/bin/bash
# pq-key-to-1password.sh (PQC B1, tsk-2026-12-20-113): SANDER runs this in his own terminal, on the machine where `op`
# is signed in (laptop/MacBook). It copies the PQ age identity from the Mini straight into 1Password as item
# `sops-age-pq-vdhinfra` in vault Employee (private to him: Connect and the service accounts cannot read it, the
# same place as talos-backup-age-key), checks the copy by hash, and optionally writes the offline copy to a USB path.
# The key goes Mini -> ssh -> shell variable -> python -> op stdin. Never printed, never in argv, never in a model session.
#   ./pq-key-to-1password.sh [--offline /Volumes/USB/vdhinfra-age-pq.key]
set -euo pipefail
umask 077
OP="${OP:-op}"; ACCOUNT="${OP_ACCOUNT:-vdhict.1password.com}"; VAULT="${VAULT:-Employee}"
ITEM="${ITEM:-sops-age-pq-vdhinfra}"; MINI="${MINI:-vdhmini01}"
KEYFILE='~/Code/homelab-migration/config/age.key'
OFFLINE=""; [ "${1:-}" = "--offline" ] && OFFLINE="${2:?give the USB path}"
PY=/usr/bin/python3

"$OP" whoami --account "$ACCOUNT" >/dev/null 2>&1 || eval "$("$OP" signin --account "$ACCOUNT")"
if "$OP" item get "$ITEM" --vault "$VAULT" --account "$ACCOUNT" >/dev/null 2>&1; then
  echo "item $ITEM already exists in $VAULT; not overwritten (check by hand)"; exit 3
fi
N=$(ssh "$MINI" "grep -c '^AGE-SECRET-KEY-PQ-' $KEYFILE")
[ "$N" = 1 ] || { echo "expected exactly 1 PQ identity on the Mini, found $N; stop"; exit 1; }
K=$(ssh "$MINI" "grep '^AGE-SECRET-KEY-PQ-' $KEYFILE")
case "$K" in AGE-SECRET-KEY-PQ-*) ;; *) echo "unexpected key shape; stop"; exit 1;; esac

if [ -n "$OFFLINE" ]; then
  printf '%s\n' "$K" > "$OFFLINE"; chmod 600 "$OFFLINE" 2>/dev/null || true
  echo "offline copy written: $OFFLINE ($(wc -c < "$OFFLINE" | tr -d ' ') bytes)"
fi

printf '%s' "$K" | "$PY" -I -c '
import json,sys
k=sys.stdin.read().strip()
print(json.dumps({"title":sys.argv[1],"category":"API_CREDENTIAL","fields":[
 {"id":"credential","type":"CONCEALED","label":"credential","value":k},
 {"id":"notesPlain","type":"STRING","purpose":"NOTES","label":"notesPlain","value":
  "SOPS age PQ (ML-KEM hybrid) identity for vdhinfra and home-infra, created 2026-12-20. Opens every SOPS file in both repos. Lives on the Mini in config/age.key (second line). Offline copy next to the old age key (DR runbook C.2)."}]}))' "$ITEM" \
| "$OP" item create --vault "$VAULT" --account "$ACCOUNT" - >/dev/null

# read back and compare by hash (no value shown)
A=$(printf '%s' "$K" | "$PY" -I -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest()[:12])')
B=$("$OP" item get "$ITEM" --vault "$VAULT" --account "$ACCOUNT" --fields label=credential --reveal | "$PY" -I -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest()[:12])')
unset K
[ "$A" = "$B" ] && echo "written: $ITEM in vault $VAULT, readback hash matches ($A)" || { echo "READBACK MISMATCH ($A vs $B); do not trust the copy"; exit 1; }
