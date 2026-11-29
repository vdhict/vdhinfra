#!/bin/sh
# chg-2026-11-28-104 C3: runs INSIDE the DRILL pod only (DRILL database).
# Mints the drill token with an in-pod redirect to /tmp/drill.tok (emptyDir,
# gone at teardown); prints only its byte count. Also creates the per-drill
# HMAC key /tmp/drill.key (C1). Admin login is resolved in-pod, never printed.
set -eu
umask 077
[ -s /tmp/drill.key ] || head -c 32 /dev/urandom | xxd -p -c 64 > /tmp/drill.key
echo "key bytes=$(wc -c < /tmp/drill.key)"
u=$(forgejo admin user list --admin 2>/dev/null | awk 'NR==2 {print $2}')
[ -n "$u" ] || { echo "no admin user"; exit 1; }
forgejo admin user generate-access-token --username "$u" --token-name drill-chg-2026-11-28-104 \
  --scopes "write:repository,write:issue,read:user" --raw > /tmp/drill.tok 2>/dev/null
unset u
echo "token bytes=$(wc -c < /tmp/drill.tok)"
