#!/bin/bash
# connect-new.sh (PQC rank 3, tsk-2026-12-20-113): SANDER runs this in his own terminal (not in a model session).
# Makes a NEW 1Password Connect server (new credentials file) with a new token per store, puts each token into the
# 1Password item the cluster reads it from, and ships credentials + the home-infra token to the Mini (mode 600).
# Nothing is printed except names and counts; token values travel op -> variable -> op/ssh stdin only.
# Run on a machine where `op` is signed in to the account that owns the vaults (vdhict.1password.com): the laptop.
#   ./connect-new.sh --dry-run        show the plan, call nothing
#   ./connect-new.sh                  do it (asks for Touch ID once through op)
#   ./connect-new.sh --retire-old NAME   AFTER the team verified: delete the old Connect server (kills old tokens)
set -euo pipefail
umask 077
OP="${OP:-op}"
ACCOUNT="${OP_ACCOUNT:-vdhict.1password.com}"
MINI="${MINI:-vdhmini01}"
DEST='~/pqc-a/login-state/connect-new'
SERVER="${SERVER:-vdhinfra-pq-$(date +%Y%m%d)}"
DRY=0; [ "${1:-}" = "--dry-run" ] && DRY=1

# server vaults = every vault a token below is scoped to (measured 2026-12-20 with the live tokens)
VAULTS="home-infra,mypka-cluster,passkey-point-devtenant-build,passkey-point-devtenant-ops,passkey-point-dev,passkey-point-dev-app,passkey-point-lab"
# token-name | scope vault[,perm] | item vault | item title ("-" = the SOPS token, shipped to the Mini)
TABLE='
sops-home-infra|home-infra,r|-|-
store-devtenant-build|passkey-point-devtenant-build,r|home-infra|op-connect-token-passkey-point-devtenant-build
store-devtenant-ops|passkey-point-devtenant-ops,r|home-infra|op-connect-token-passkey-point-devtenant-ops
store-mypka|mypka-cluster,r|home-infra|onepassword-mypka
store-dev|passkey-point-dev,r|home-infra|op-connect-token-passkey-point-dev
store-dev-app|passkey-point-dev-app,r|home-infra|op-connect-token-passkey-point-dev-app
store-lab|passkey-point-lab,r|home-infra|op-connect-token-passkey-point-lab
write-dev|passkey-point-dev|passkey-point-devtenant-build|connect-write-token-passkey-point-dev
write-dev-app|passkey-point-dev-app|passkey-point-devtenant-build|connect-write-token-passkey-point-dev-app
write-devtenant-ops|passkey-point-devtenant-ops|passkey-point-devtenant-ops|op-connect-write-token
'
if [ "${1:-}" = "--retire-old" ]; then
  OLD="${2:?server name}"; echo "servers:"; "$OP" connect server list --account "$ACCOUNT"
  read -r -p "Delete Connect server '$OLD' (its credentials and tokens stop working)? type yes: " A
  [ "$A" = yes ] && "$OP" connect server delete "$OLD" --account "$ACCOUNT" && echo "deleted $OLD"; exit 0
fi

echo "Connect server: $SERVER; vaults: $VAULTS"
echo "$TABLE" | grep -v '^$' | while IFS='|' read -r n scope ivault item; do
  echo "  token $SERVER-$n scope=$scope -> ${item/#-/(file on the Mini)} ${ivault/#-/}"
done
[ "$DRY" = 1 ] && { echo "DRY RUN: nothing called"; exit 0; }

W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
"$OP" whoami --account "$ACCOUNT" >/dev/null 2>&1 || eval "$("$OP" signin --account "$ACCOUNT")"
( cd "$W" && "$OP" connect server create "$SERVER" --vaults "$VAULTS" --account "$ACCOUNT" >/dev/null )
[ -s "$W/1password-credentials.json" ] || { echo "no credentials file written; stop"; exit 1; }
base64 < "$W/1password-credentials.json" | tr -d '\n' > "$W/credentials.b64"
echo "server created, credentials file $(wc -c < "$W/1password-credentials.json" | tr -d ' ') bytes"

N=0
echo "$TABLE" | grep -v '^$' | while IFS='|' read -r n scope ivault item; do
  tok="$("$OP" connect token create "$SERVER-$n" --server "$SERVER" --vault "$scope" --account "$ACCOUNT" < /dev/null)"
  if [ "$item" = "-" ]; then
    printf %s "$tok" > "$W/token.home-infra"
  else
    "$OP" item get "$item" --vault "$ivault" --account "$ACCOUNT" --format json < /dev/null \
    | TOK="$tok" /usr/bin/python3 -I -c '
import json,os,sys
d=json.load(sys.stdin); n=0
for f in d.get("fields",[]):
    if f.get("id")=="credential" or f.get("label")=="credential":
        f["value"]=os.environ["TOK"]; n+=1
assert n==1, "expected exactly one credential field, found %d" % n
print(json.dumps(d))' > "$W/item.json"
    "$OP" item edit "$item" --vault "$ivault" --account "$ACCOUNT" --template "$W/item.json" >/dev/null < /dev/null
    rm -f "$W/item.json"
  fi
  unset tok
  echo "  ok: $SERVER-$n -> ${item/#-/token.home-infra}"
done

# ship to the Mini over ssh stdin (never argv, never a terminal)
ssh "$MINI" "umask 077; mkdir -p $DEST && cat > $DEST/credentials.b64" < "$W/credentials.b64"
ssh "$MINI" "umask 077; cat > $DEST/token.home-infra" < "$W/token.home-infra"
ssh "$MINI" "echo '$SERVER' > $DEST/server-name; ls -l $DEST | awk '{print \$1, \$5, \$9}'"
echo "Klaar. Zeg tegen Larry: connect staat klaar ($SERVER). Het team wisselt nu en controleert."
