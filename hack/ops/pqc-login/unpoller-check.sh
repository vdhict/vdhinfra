#!/bin/bash
# unpoller-check.sh (PQC rank 14, tsk-2026-12-20-113), team: does the old unpoller UniFi account still exist?
# Takes the account name and password from the last git revision that carried
# observability/unpoller/app/secrets.sops.yaml, tries ONE login on the UDM and prints only the HTTP code:
#   200 = account still exists (Sander deletes it, then run again: expect 401/403)
#   401/403 = account gone or password wrong (both mean the old credential is dead)
#   429 = UDM rate limit; wait 15 minutes and run again.
# Never prints the account name or the password.
set -uo pipefail
umask 077
REPO="${REPO:-$HOME/Code/homelab-migration/vdhinfra-login-bundle}"
UDM="${UDM:-https://172.16.2.1}"
export SOPS_AGE_KEY_FILE="$HOME/Code/homelab-migration/config/age.key"   # both identities; mise may point elsewhere
F='kubernetes/main/apps/observability/unpoller/app/secrets.sops.yaml'
cd "$REPO"
REV=$(git log --all -1 --format=%H -- "$F")
[ -n "$REV" ] || { echo "no revision carries $F"; exit 1; }
if git cat-file -e "$REV:$F" 2>/dev/null; then SRC="$REV"; else SRC="$REV^"; fi
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
git show "$SRC:$F" > "$T/s.yaml"
sops -d --input-type yaml --output-type json "$T/s.yaml" 2>"$T/sops.err" | /usr/bin/python3 -I -c '
import json,sys
sd=json.load(sys.stdin).get("stringData") or {}
print(json.dumps({"username":sd["UP_UNIFI_DEFAULT_USER"],"password":sd["UP_UNIFI_DEFAULT_PASS"],"remember":False}))' > "$T/body.json"
[ -s "$T/body.json" ] || { echo "sops failed: $(head -c 200 "$T/sops.err")"; exit 1; }
echo "credentials read from revision ${SRC:0:8}; account name length $(/usr/bin/python3 -I -c 'import json;print(len(json.load(open("'"$T"'/body.json"))["username"]))')"
CODE=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 20 -H 'Content-Type: application/json' --data @"$T/body.json" "$UDM/api/auth/login" || true)
echo "UDM login with the old unpoller credentials: HTTP $CODE"
case "$CODE" in 200) echo "RESULT: the account STILL EXISTS";; 401|403) echo "RESULT: the old credential does not work (account gone)";; 429) echo "RESULT: rate limited, retry later";; *) echo "RESULT: unclear ($CODE)";; esac
