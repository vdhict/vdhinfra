#!/usr/bin/env bash
# Rotate the forge bot token of the Passkey Point release (user pka-release, team release-write: packages write on
# passkey-point only). Run on the Mini every 90 days (reminder card), or at once when the token may have leaked.
# New token (scopes write:package, read:repository) -> auth.json of the build machine (vdhwslin01, user agent) and the
# cluster Secret pp-release-registry -> checked against the registry -> the older tokens of the user are deleted.
# Forgejo access tokens carry no expiry of their own, so the expiry is this rotation: the token name holds the issue
# date (pp-release-YYYYMMDD-HHMMSS, UTC) and the due date is issue + 90 days. The token is never printed.
# One run at a time (lock directory). The build machine is checked before anything is minted. A failure before auth.json is being written deletes the new
# token again. From that write on it may be in use, so it stays; run again and the next good run removes the leftovers.
# Needs cluster write rights (exec in devtools, apply in pp-release): not possible from an unattended team round.
# If the 1Password item forgejo-pka-release (field token) exists, replace the Secret by externalsecret-registry.yaml.example
# and drop the kubectl apply step: then 1Password is the one home and this script only mints and stores there.
set -euo pipefail
export PATH=$PATH:$HOME/.local/share/mise/shims
cd "$(dirname "$0")/../.."
U=pka-release; NAME=pp-release-$(date -u +%Y%m%d-%H%M%S); DUE=$(date -u -v+90d +%F 2>/dev/null || date -u -d '+90 days' +%F)
umask 077; TMP=$(mktemp -d); UNUSED=0
# One rotation at a time: a second run would delete the token of the first. mkdir is atomic; the lock goes with this run.
LOCK=$HOME/.local/state/pp-release-token-rotate.lock; LOCKED=0  # fixed path, no environment override
cleanup() {
  rc=$?
  if [ "$UNUSED" = 1 ]; then
    psql "delete from access_token where name='$NAME' and uid=(select id from \"user\" where name='$U')" >/dev/null \
      && echo "new token $NAME deleted again, older tokens kept; run again before the next build" >&2 \
      || echo "delete the unused token $NAME of $U by hand" >&2
  fi
  # the lock is released only after the unused token is gone: a retry cannot race this cleanup
  [ "$LOCKED" = 0 ] || rmdir "$LOCK" 2>/dev/null || true
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
mkdir -p "$(dirname "$LOCK")" 2>/dev/null; mkdir "$LOCK" 2>/dev/null || { echo "another rotation is running (lock $LOCK); nothing changed" >&2; exit 1; }
LOCKED=1
ssh -o BatchMode=yes -o ConnectTimeout=10 vdhwslin01 true </dev/null \
  || { echo "vdhwslin01 not reachable: wake it (pka-run) and run again; nothing changed" >&2; exit 1; }
PG=$(kubectl -n devtools get pods -l cnpg.io/cluster=forge-pg,cnpg.io/instanceRole=primary -o name | head -1)
psql() { kubectl -n devtools exec "$PG" -c postgres -- psql -d forgejo -At -c "$1"; }
[ "$(psql "select count(*) from access_token where name='$NAME' and uid=(select id from \"user\" where name='$U')")" = 0 ] \
  || { echo "a token named $NAME exists already (rotated today?)" >&2; exit 1; }
UNUSED=1
kubectl -n devtools exec deploy/forgejo -c forgejo -- forgejo admin user generate-access-token --username "$U" \
  --token-name "$NAME" --scopes write:package,read:repository --raw 2>/dev/null | tail -1 | tr -d '\r\n' > "$TMP/tok"
[ "$(wc -c < "$TMP/tok")" -ge 30 ] || { echo "no token minted" >&2; exit 1; }
python3 - "$U" "$TMP" <<'PY'
import sys, json, base64
u, t = sys.argv[1], sys.argv[2]
a = base64.b64encode((u + ':' + open(t + '/tok').read()).encode()).decode()
json.dump({"auths": {"forge.bluejungle.net": {"auth": a}}}, open(t + '/config.json', 'w'))
PY
code=$(python3 - "$TMP" <<'PY'
import sys, json, base64, urllib.request, urllib.error
a = json.load(open(sys.argv[1] + '/config.json'))['auths']['forge.bluejungle.net']['auth']
r = urllib.request.Request('https://forge.bluejungle.net/v2/', headers={'Authorization': 'Basic ' + a})
try: print(urllib.request.urlopen(r, timeout=20).status)
except urllib.error.HTTPError as e: print(e.code)
PY
)
[ "$code" = 200 ] || { echo "registry did not accept the new token (HTTP $code); old token kept" >&2; exit 1; }
UNUSED=0  # a lost connection can hide a successful write
ssh -o BatchMode=yes vdhwslin01 'umask 077; python3 -c "
import sys, json, os
p = os.path.expanduser(\"~/.config/containers/auth.json\")
new = json.load(sys.stdin)
d = json.load(open(p)) if os.path.exists(p) else {}
d.setdefault(\"auths\", {}).update(new[\"auths\"])
json.dump(d, open(p + \".new\", \"w\")); os.replace(p + \".new\", p); os.chmod(p, 0o600)"' < "$TMP/config.json" \
  || { echo "writing auth.json on vdhwslin01 failed or unknown: both tokens kept, run again before the next build" >&2; exit 1; }
kubectl -n pp-release create secret generic pp-release-registry --type=kubernetes.io/dockerconfigjson \
  --from-file=.dockerconfigjson="$TMP/config.json" --dry-run=client -o yaml | kubectl apply -f - >/dev/null 2>&1 \
  || { echo "Secret pp-release-registry not updated; auth.json has the new token, older tokens kept: run again" >&2; exit 1; }
gone=$(psql "delete from access_token where uid=(select id from \"user\" where name='$U') and name<>'$NAME' returning 1") \
  || { echo "new token in place, but deleting the older tokens failed: they are STILL VALID, run again" >&2; exit 1; }
echo "deleted $(printf '%s\n' "$gone" | grep -c "^1$" || true) older token(s)"
echo "token $NAME issued $(date -u +%F), rotate by $DUE (registry HTTP $code, auth.json and Secret pp-release-registry updated)"
