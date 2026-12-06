#!/usr/bin/env bash
# chg-2026-10-07-007 route A lifecycle for a cluster-wires image version (Argus F10: the v10a wake/mint/push/revoke/dormant
# scripts of evidence 65-v10-routeA-script-v10a-*.sh, moved into the repo and parameterised by version; logic unchanged).
#
# Usage: chg-2026-10-07-007-routeA.sh wake|mint|push|revoke|dormant
# Env (all required for push; VER for every step):
#   ROUTEA_WORK  0700 scratch work dir (auth/ and $VER/ evidence go there; nothing secret is printed)
#   VER          e.g. v11            TAG       e.g. v11-5f3ba77 (local manifest localhost/<name>:$TAG, remote tag)
#   ROUTEA_REPO  optional, default wires-publisher/cluster-wires (also wires-publisher/teamregie)
#   WANT WANT_AMD WANT_ARM           index + child digests as measured on the loopback registry
#   CFG_AMD CFG_ARM                  config digests (= locally built image IDs)
#   PREV_TAG PREV_IDX PREV_CHILDREN  previous version that must stay untouched (children space-separated)
# Never prints the password or token. Evidence: digests, HTTP codes, names.
set -euo pipefail
umask 077
H=$(cd "$(dirname "$0")" && pwd)
S=${ROUTEA_WORK:?set ROUTEA_WORK}; V=${VER:?set VER}
export ROUTEA_WORK
A="$S/auth"; E="$S/${V}a"; mkdir -p "$A" "$E"; TS=$(date -u +%Y%m%dT%H%M%SZ)
BOT="$H/chg-2026-10-07-007-forge-as-bot.sh"; TOK="$H/chg-2026-10-07-007-forge-as-token.sh"
P=$HOME/.local/opt/podman-6.1.3/bin/podman
CR=$HOME/.local/share/mise/installs/aqua-google-go-containerregistry/latest/crane
REPO=${ROUTEA_REPO:-wires-publisher/cluster-wires}   # ROUTEA_REPO=wires-publisher/teamregie for the Teamregie image
kc() { eval "$(mise env -s bash 2>/dev/null)" 2>/dev/null; kubectl "$@"; }

wake() {
  openssl rand -base64 48 | tr -d '\n/+=' | cut -c1-48 > "$A/bot.pass"
  printf '\n' >> "$A/bot.pass"
  echo "bot.pass mode $(stat -f %Lp "$A/bot.pass") len $(head -1 "$A/bot.pass" | tr -d '\n' | wc -c | tr -d ' ')"
  kc -n devtools exec -i deploy/forgejo -c forgejo -- sh -c 'IFS= read -r P; forgejo admin user change-password -u wires-publisher -p "$P" --must-change-password=false' \
    < "$A/bot.pass" > "$A/wake-chpw.out" 2>&1
  grep -q 'successfully updated' "$A/wake-chpw.out" && echo "change-password: success line present" || { echo "STOP change-password failed"; exit 2; }
  "$BOT" GET /api/v1/user > "$A/wake-check.out"
  tail -1 "$A/wake-check.out"
  sed '$d' "$A/wake-check.out" | jq -c '{login, id, is_admin, restricted, visibility}'
}

mint() {
  "$BOT" POST /api/v1/users/wires-publisher/tokens \
    "{\"name\":\"cluster-wires-$V-routeA-$(date -u +%Y%m%d)\",\"scopes\":[\"write:package\"]}" > "$A/token.resp"
  tail -1 "$A/token.resp"
  grep -q '^HTTP 201$' "$A/token.resp" || { sed '$d' "$A/token.resp" | jq -c '{message}' 2>/dev/null; : > "$A/token.resp"; echo "STOP mint not 201"; exit 2; }
  sed '$d' "$A/token.resp" | jq -r '.sha1' > "$A/bot.token"
  sed '$d' "$A/token.resp" | jq -c '{id, name, scopes}' | tee "$A/token.meta"
  : > "$A/token.resp"
  printf '{"auths":{"forge.bluejungle.net":{"auth":"%s"}}}\n' \
    "$(printf 'wires-publisher:%s' "$(head -1 "$A/bot.token")" | base64 | tr -d '\n')" > "$A/wires-publisher-auth.json"
  stat -f '%N mode %Lp size %z' "$A/bot.token" "$A/wires-publisher-auth.json" "$A/token.resp" | sed "s|$S/||"
  { echo "# token $(jq -r .id "$A/token.meta") scope tests $TS"
    "$TOK" /api/v1/user /api/v1/user/repos '/api/v1/packages/wires-publisher?type=container' \
      '/api/v1/packages/VDHICT?type=container' /api/v1/repos/VDHICT/passkey-point /api/v1/admin/users; } | tee "$E/token-tests-$TS.txt"
  { echo "# versions before $TS"
    "$BOT" GET '/api/v1/packages/wires-publisher?type=container' | sed '$d' | jq -c '[.[] | {name, version, created_at}]'; } | tee "$E/versions-before-$TS.txt"
  F="$E/token-tests-$TS.txt"
  grep -q "^/api/v1/packages/wires-publisher?type=container -> 200$" "$F" || { echo "STOP token cannot read own packages"; exit 3; }
  [ "$(grep -c -- '-> 403$' "$F")" = 5 ] || { echo "STOP token scope wider than write:package (expected 5x 403)"; exit 3; }
  echo "OK token scope as v8"
}

push() {
  : "${TAG:?}" "${WANT:?}" "${WANT_AMD:?}" "${WANT_ARM:?}" "${CFG_AMD:?}" "${CFG_ARM:?}" "${PREV_TAG:?}" "${PREV_IDX:?}" "${PREV_CHILDREN:?}"
  SRC=localhost/${REPO#*/}:$TAG; DST=docker://forge.bluejungle.net/$REPO:$TAG
  AUTH="$A/wires-publisher-auth.json"
  [ "$(stat -f %Lp "$AUTH")" = 600 ] || { echo "STOP authfile not 0600"; exit 2; }
  "$TOK" '/api/v1/packages/wires-publisher?type=container' | tee "$E/pre-$TS.txt"
  grep -q -- '-> 200$' "$E/pre-$TS.txt" || { echo "STOP token cannot reach wires-publisher packages"; exit 3; }
  VIS=$("$BOT" GET /api/v1/user | sed '$d' | jq -r .visibility); echo "owner visibility $VIS" | tee -a "$E/pre-$TS.txt"
  [ "$VIS" = private ] || { echo "STOP owner namespace not private"; exit 3; }
  "$P" manifest push --all --authfile "$AUTH" --digestfile "$E/digest-$TS.txt" "$SRC" "$DST" > "$E/push-$TS.log" 2>&1
  GOT=$(cat "$E/digest-$TS.txt"); echo "pushed index $GOT"
  [ "$GOT" = "$WANT" ] || { echo "STOP digest mismatch (want $WANT)"; exit 4; }
  BT=$(curl -sS -K <(printf 'user = "wires-publisher:%s"\n' "$(head -1 "$A/bot.token")") \
    "https://forge.bluejungle.net/v2/token?service=container_registry&scope=repository:$REPO:pull" | jq -r '.token // empty')
  [ -n "$BT" ] || { echo "STOP no registry bearer"; exit 5; }
  get() { curl -sS -K <(printf 'header = "Authorization: Bearer %s"\n' "$BT") \
    -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json' \
    "https://forge.bluejungle.net/v2/$REPO/manifests/$1" > "$2"; }
  get "$WANT" "$E/readback-index-$TS.json"
  get "$WANT_AMD" "$E/readback-amd64-$TS.json"
  get "$WANT_ARM" "$E/readback-arm64-$TS.json"
  BT=""
  jq -c '[.manifests[] | {a: .platform.architecture, d: .digest}]' "$E/readback-index-$TS.json"
  for x in "index $WANT" "amd64 $WANT_AMD" "arm64 $WANT_ARM"; do
    set -- $x; Hh="sha256:$(shasum -a 256 "$E/readback-$1-$TS.json" | cut -c1-64)"
    if [ "$Hh" = "$2" ]; then echo "readback $1 hash OK $Hh"; else echo "readback $1 hash MISMATCH got $Hh want $2"; fi
  done | tee "$E/readback-hashes-$TS.txt"
  grep -q MISMATCH "$E/readback-hashes-$TS.txt" && { echo "STOP read-back hash mismatch"; exit 6; }
  jq -e --arg a "$WANT_AMD" --arg r "$WANT_ARM" '([.manifests[]|select(.platform.architecture=="amd64")|.digest][0]==$a) and ([.manifests[]|select(.platform.architecture=="arm64")|.digest][0]==$r)' "$E/readback-index-$TS.json" >/dev/null || { echo "STOP child digests differ"; exit 7; }
  DC="$A/$V-docker"; mkdir -p "$DC"; cp "$AUTH" "$DC/config.json"; chmod 600 "$DC/config.json"
  for x in "amd64 $WANT_AMD $CFG_AMD" "arm64 $WANT_ARM $CFG_ARM"; do
    set -- $x
    DOCKER_CONFIG="$DC" "$CR" validate --remote "forge.bluejungle.net/$REPO@$2" > "$E/pull-$1-$TS.txt" 2>&1 || { cat "$E/pull-$1-$TS.txt"; echo "STOP full pull $1 failed"; exit 8; }
    CFG=$(DOCKER_CONFIG="$DC" "$CR" manifest "forge.bluejungle.net/$REPO@$2" | jq -r .config.digest)
    echo "pull $1 $2 crane validate rc 0 ($(tail -1 "$E/pull-$1-$TS.txt")), config $CFG" | tee -a "$E/pull-$1-$TS.txt"
    [ "$CFG" = "$3" ] || { echo "STOP $1 config $CFG != built $3"; exit 9; }
  done
  IDX=$(DOCKER_CONFIG="$DC" "$CR" digest "forge.bluejungle.net/$REPO:$TAG")
  echo "tag $TAG resolves to $IDX" | tee "$E/tag-$TS.txt"; [ "$IDX" = "$WANT" ] || { echo "STOP tag digest"; exit 10; }
  PV=$(DOCKER_CONFIG="$DC" "$CR" digest "forge.bluejungle.net/$REPO:$PREV_TAG")
  echo "tag $PREV_TAG resolves to $PV" | tee "$E/prev-untouched-$TS.txt"
  [ "$PV" = "$PREV_IDX" ] || { echo "STOP $PREV_TAG tag moved"; exit 11; }
  for d in $PREV_CHILDREN; do
    Hh=$(DOCKER_CONFIG="$DC" "$CR" manifest "forge.bluejungle.net/$REPO@$d" | shasum -a 256 | cut -c1-64)
    echo "$PREV_TAG child $d re-hash sha256:$Hh" | tee -a "$E/prev-untouched-$TS.txt"; [ "sha256:$Hh" = "$d" ] || { echo "STOP $PREV_TAG child changed"; exit 12; }
  done
  { echo "# versions after $TS"; "$BOT" GET '/api/v1/packages/wires-publisher?type=container' | sed '$d' | jq -c '[.[] | {name, version, created_at}]'; } | tee "$E/versions-after-$TS.txt"
  echo "OK $V on forge: $REPO@$WANT (evidence $E/*-$TS.*)"
}

revoke() {
  ID=$(jq -r .id "$A/token.meta"); NM=$(jq -r .name "$A/token.meta")
  case "$NM" in "cluster-wires-$V-routeA-"*) ;; *) echo "STOP token.meta is not the $V token ($NM)"; exit 1;; esac
  DEL=$("$BOT" DELETE /api/v1/users/wires-publisher/tokens/$ID | tail -1)
  echo "DELETE tokens/$ID -> $DEL" | tee "$E/revoke-$TS.txt"
  [ "$DEL" = "HTTP 204" ] || { echo "STOP DELETE not 204, nothing emptied"; exit 2; }
  U=$("$TOK" /api/v1/user)
  echo "token $U" | tee -a "$E/revoke-$TS.txt"
  Vc=$(curl -sS -o /dev/null -w '%{http_code}' -K <(printf 'user = "wires-publisher:%s"\n' "$(head -1 "$A/bot.token")") \
    "https://forge.bluejungle.net/v2/token?service=container_registry&scope=repository:$REPO:pull")
  echo "token /v2/token -> $Vc" | tee -a "$E/revoke-$TS.txt"
  L=$("$BOT" GET /api/v1/users/wires-publisher/tokens | sed '$d' | jq -c '[.[] | {id, name}]')
  echo "token list -> $L" | tee -a "$E/revoke-$TS.txt"
  case "$U" in *'-> 401') ;; *) echo "STOP /api/v1/user not 401"; exit 3;; esac
  [ "$Vc" = 401 ] || { echo "STOP /v2/token not 401"; exit 4; }
  echo "$L" | jq -e --arg i "$ID" 'all(.[]; .id != ($i|tonumber))' >/dev/null || { echo "STOP id $ID still listed"; exit 5; }
  : > "$A/bot.token"; : > "$A/wires-publisher-auth.json"; mkdir -p "$A/$V-docker"; : > "$A/$V-docker/config.json"
  stat -f "%N %z" "$A/bot.token" "$A/wires-publisher-auth.json" "$A/$V-docker/config.json" | sed "s|$S/||" | tee -a "$E/revoke-$TS.txt"
  echo "OK token $ID dead, local copies emptied"
}

dormant() {
  kc -n devtools exec deploy/forgejo -c forgejo -- sh -c 'P=$(head -c 48 /dev/urandom | base64 | tr -d "\n"); forgejo admin user change-password -u wires-publisher -p "$P" --must-change-password=false; P=""' \
    > "$A/dormant2-chpw.out" 2>&1
  grep -q 'successfully updated' "$A/dormant2-chpw.out" || { echo "STOP change-password failed"; exit 2; }
  echo "change-password (in-pod random): success" | tee "$E/dormant-$TS.txt"
  C=$("$BOT" GET /api/v1/user | tail -1)
  echo "previous password GET /api/v1/user -> $C" | tee -a "$E/dormant-$TS.txt"
  [ "$C" = "HTTP 401" ] || { echo "STOP previous password still works"; exit 3; }
  : > "$A/bot.pass"
  stat -f '%N %z' "$A/bot.pass" "$A/bot.curlcfg" "$A/bot.token" "$A/tok.hdr" "$A/wires-publisher-auth.json" "$A/token.resp" | sed "s|$S/||" | tee -a "$E/dormant-$TS.txt"
  kc -n devtools exec deploy/forgejo -c forgejo -- forgejo admin user list 2>/dev/null | awk '$2=="wires-publisher"{print "cli list: id "$1" user "$2" active "$(NF-2)" admin "$(NF-1)" 2fa "$NF}' | tee -a "$E/dormant-$TS.txt"
}

case "${1:-}" in wake|mint|push|revoke|dormant) "$1" ;; *) echo "usage: $0 wake|mint|push|revoke|dormant"; exit 64;; esac
