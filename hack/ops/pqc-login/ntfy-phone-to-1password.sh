#!/bin/bash
# ntfy-phone-to-1password.sh (PQC rank 8, tsk-2026-12-20-113): SANDER runs this on the machine where `op` is signed in.
# Copies the NEW owner-phone ntfy token from the cluster Secret (ntfy/ntfy-phone-token, read on the Mini over ssh) into
# 1Password item `ntfy-phone` in vault home-infra (create it, or update the credential field if it exists).
# The token goes Mini -> ssh -> python -> op stdin; never printed, never in argv, never in a model session.
# Then, on the phone: 1Password app > ntfy-phone > copy the credential; ntfy app: see the card.
set -euo pipefail
umask 077
OP="${OP:-op}"; ACCOUNT="${OP_ACCOUNT:-vdhict.1password.com}"; VAULT="${VAULT:-home-infra}"
ITEM="${ITEM:-ntfy-phone}"; MINI="${MINI:-vdhmini01}"; PY=/usr/bin/python3
"$OP" whoami --account "$ACCOUNT" >/dev/null 2>&1 || eval "$("$OP" signin --account "$ACCOUNT")"
T=$(ssh "$MINI" "bash -lc 'cd ~/Code/homelab-migration/vdhinfra-login-bundle && eval \"\$(mise env -s bash 2>/dev/null)\" && kubectl -n ntfy get secret ntfy-phone-token -o jsonpath={.data.token}'" | base64 -d)
case "$T" in tk_*) [ "${#T}" = 32 ] || { echo "unexpected token length"; exit 1; };; *) echo "unexpected token shape"; exit 1;; esac
if "$OP" item get "$ITEM" --vault "$VAULT" --account "$ACCOUNT" >/dev/null 2>&1; then
  "$OP" item get "$ITEM" --vault "$VAULT" --account "$ACCOUNT" --format json | TOK="$T" "$PY" -I -c '
import json,os,sys
d=json.load(sys.stdin); n=0
for f in d.get("fields",[]):
    if f.get("id")=="credential" or f.get("label")=="credential": f["value"]=os.environ["TOK"]; n+=1
assert n==1, "expected exactly one credential field"
print(json.dumps(d))' > "${TMPDIR:-/tmp}/ntfy-phone.$$.json"
  "$OP" item edit "$ITEM" --vault "$VAULT" --account "$ACCOUNT" --template "${TMPDIR:-/tmp}/ntfy-phone.$$.json" >/dev/null
  rm -f "${TMPDIR:-/tmp}/ntfy-phone.$$.json"; echo "updated item $ITEM in $VAULT (credential replaced)"
else
  printf '%s' "$T" | "$PY" -I -c '
import json,sys
t=sys.stdin.read().strip()
print(json.dumps({"title":sys.argv[1],"category":"API_CREDENTIAL","fields":[
 {"id":"username","type":"STRING","label":"username","value":"owner-phone"},
 {"id":"credential","type":"CONCEALED","label":"credential","value":t},
 {"id":"hostname","type":"STRING","label":"hostname","value":"https://ntfy.bluejungle.net"},
 {"id":"topics","type":"STRING","label":"topics (read-only)","value":"alerts, gezin, gezin-test"}],
 "urls":[{"primary":True,"href":"https://ntfy.bluejungle.net"}]}))' "$ITEM" | "$OP" item create --vault "$VAULT" --account "$ACCOUNT" - >/dev/null
  echo "created item $ITEM in $VAULT"
fi
A=$(printf '%s' "$T" | "$PY" -I -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.read().encode()).hexdigest()[:12])')
B=$("$OP" item get "$ITEM" --vault "$VAULT" --account "$ACCOUNT" --fields label=credential --reveal | "$PY" -I -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest()[:12])')
unset T; [ "$A" = "$B" ] && echo "readback hash matches ($A)" || { echo "READBACK MISMATCH"; exit 1; }
