#!/usr/bin/env bash
# chg-2026-10-30-004 (tsk-2026-10-30-010): publish the print3d image (single arch, linux/amd64: the Orca AppImage is
# x86_64 only) to forge.bluejungle.net/wires-publisher/print3d, the registry and owner the cluster-wires pull secret
# (ExternalSecret mypka/cluster-wires-registry) already reads.
#
# Copy of the push step of hack/ops/chg-2026-10-07-007-routeA.sh, changed only where the image differs:
#   * one child (amd64) instead of two; the local index is built here from the one local image;
#   * no previous version to keep untouched: the step refuses unless the package has NO version yet (first publish);
#     a later version must use a copy with the PREV_* checks of routeA.
# wake / mint / revoke / dormant are NOT copied: run them from routeA unchanged with
#   ROUTEA_REPO=wires-publisher/print3d VER=print3d-v1 ROUTEA_WORK=<0700 dir>
# so the bot password, the write:package token and its revoke follow the reviewed path. Run revoke and dormant after
# EVERY push attempt, also after a STOP exit (Argus 16-11 C2).
#
# Changes after Argus 16-11 (ops/evidence/chg-2026-10-30-004/argus-print3d-publish-20261116T071000Z.txt):
#   B1 first-publish guard: the registry tag list for print3d must answer 404, AND every page of the package list
#      (filtered on print3d, HTTP 200 checked per page) must hold no print3d version;
#   B2 the index step refuses unless LOCAL_IMAGE carries label org.opencontainers.image.revision=$REV and both the smoke
#      evidence (SMOKE_EV) and the trivy gate evidence (SCAN_EV) name exactly that image id with a PASS line;
#   C1 ROUTEA_WORK must be mode 700; C3 the loopback registry:2 is pinned by digest;
#   C5 the readback Accept header also takes Docker manifest formats; every readback is re-hashed against the
#      expected digest, so a format switch can only fail closed.
#
# Usage:
#   chg-2026-10-30-004-print3d-publish.sh index   (env: ROUTEA_WORK TAG LOCAL_IMAGE REV SMOKE_EV SCAN_EV)
#       build localhost/print3d:$TAG as a one-child manifest list from LOCAL_IMAGE, push it to a loopback registry and
#       print WANT (index) WANT_AMD (child) CFG_AMD (config = local image id). No credential.
#   chg-2026-10-30-004-print3d-publish.sh push    (env: ROUTEA_WORK VER TAG WANT WANT_AMD CFG_AMD)
#       push the list to the forge; refuse on any digest mismatch; read back + re-hash; crane validate the child.
# Never prints the password or token. Evidence goes to $ROUTEA_WORK/${VER}a/ (digests, HTTP codes, names).
set -euo pipefail
umask 077
H=$(cd "$(dirname "$0")" && pwd)
S=${ROUTEA_WORK:?set ROUTEA_WORK}
[ "$(stat -f %Lp "$S")" = 700 ] || { echo "STOP ROUTEA_WORK not mode 700"; exit 2; }
P=$HOME/.local/opt/podman-6.1.3/bin/podman
CR=$HOME/.local/share/mise/installs/aqua-google-go-containerregistry/latest/crane
REPO=wires-publisher/print3d
BOT="$H/chg-2026-10-07-007-forge-as-bot.sh"; TOK="$H/chg-2026-10-07-007-forge-as-token.sh"
TS=$(date -u +%Y%m%dT%H%M%SZ)
export ROUTEA_WORK

index() {
  : "${TAG:?}" "${LOCAL_IMAGE:?}" "${REV:?}" "${SMOKE_EV:?}" "${SCAN_EV:?}"
  ID=$("$P" image inspect "$LOCAL_IMAGE" --format '{{.Id}}')
  LREV=$("$P" image inspect "$LOCAL_IMAGE" --format '{{index .Labels "org.opencontainers.image.revision"}}')
  [ "$LREV" = "$REV" ] || { echo "STOP image revision label '$LREV' != REV $REV"; exit 2; }
  grep -qx "image id $ID" "$SMOKE_EV" && grep -qx "SMOKE PASS" "$SMOKE_EV" || { echo "STOP smoke evidence does not pass image $ID"; exit 2; }
  grep -qx "image id $ID" "$SCAN_EV" && grep -qx "SCAN GATE PASS" "$SCAN_EV" || { echo "STOP scan evidence does not pass image $ID"; exit 2; }
  echo "bound: image $ID revision $REV smoke $SMOKE_EV scan $SCAN_EV"
  LIST=localhost/print3d:$TAG
  ARCH=$("$P" image inspect "$LOCAL_IMAGE" --format '{{.Architecture}}')
  [ "$ARCH" = amd64 ] || { echo "STOP local image arch $ARCH, want amd64"; exit 2; }
  CFG=sha256:$("$P" image inspect "$LOCAL_IMAGE" --format '{{.Id}}')
  "$P" manifest exists "$LIST" && { echo "STOP $LIST exists; pick a new TAG"; exit 2; }
  "$P" manifest create "$LIST" >/dev/null
  "$P" manifest add "$LIST" "containers-storage:$LOCAL_IMAGE" >/dev/null
  # Loopback registry inside the podman VM, only to measure the digests the forge must then answer with.
  N=p3d-loopback-$TS
  "$P" run -d --rm --name "$N" -p 127.0.0.1:5055:5000 docker.io/library/registry@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373 >/dev/null
  trap '"$P" stop "$N" >/dev/null 2>&1 || true' EXIT
  sleep 2
  "$P" manifest push --all --tls-verify=false --digestfile "$S/loop-digest-$TS.txt" "$LIST" "docker://127.0.0.1:5055/print3d:$TAG" >/dev/null
  WANT=$(cat "$S/loop-digest-$TS.txt")
  WANT_AMD=$(curl -sS -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' \
    "http://127.0.0.1:5055/v2/print3d/manifests/$WANT" | jq -r '[.manifests[]|select(.platform.architecture=="amd64")|.digest][0]')
  NCHILD=$(curl -sS -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' \
    "http://127.0.0.1:5055/v2/print3d/manifests/$WANT" | jq '.manifests|length')
  [ "$NCHILD" = 1 ] || { echo "STOP index has $NCHILD children"; exit 3; }
  echo "TAG=$TAG WANT=$WANT WANT_AMD=$WANT_AMD CFG_AMD=$CFG"
}

push() {
  : "${VER:?}" "${TAG:?}" "${WANT:?}" "${WANT_AMD:?}" "${CFG_AMD:?}"
  A="$S/auth"; E="$S/${VER}a"; mkdir -p "$E"
  SRC=localhost/print3d:$TAG; DST=docker://forge.bluejungle.net/$REPO:$TAG
  AUTH="$A/wires-publisher-auth.json"
  [ "$(stat -f %Lp "$AUTH")" = 600 ] || { echo "STOP authfile not 0600"; exit 2; }
  "$TOK" '/api/v1/packages/wires-publisher?type=container' | tee "$E/pre-$TS.txt"
  grep -q -- '-> 200$' "$E/pre-$TS.txt" || { echo "STOP token cannot reach wires-publisher packages"; exit 3; }
  VIS=$("$BOT" GET /api/v1/user | sed '$d' | jq -r .visibility); echo "owner visibility $VIS" | tee -a "$E/pre-$TS.txt"
  [ "$VIS" = private ] || { echo "STOP owner namespace not private"; exit 3; }
  NV=0; PG=1
  while :; do
    R=$("$BOT" GET "/api/v1/packages/wires-publisher?type=container&q=print3d&limit=50&page=$PG")
    [ "$(printf '%s\n' "$R" | tail -1)" = "HTTP 200" ] || { echo "STOP package list page $PG not HTTP 200"; exit 3; }
    B=$(printf '%s\n' "$R" | sed '$d'); N=$(printf '%s' "$B" | jq 'length')
    [ "$N" = 0 ] && break
    NV=$((NV + $(printf '%s' "$B" | jq '[.[]|select(.name=="print3d")]|length'))); PG=$((PG + 1))
    [ "$PG" -le 50 ] || { echo "STOP package list > 50 pages"; exit 3; }
  done
  echo "print3d versions before (all $((PG - 1)) pages): $NV" | tee -a "$E/pre-$TS.txt"
  [ "$NV" = 0 ] || { echo "STOP print3d already has versions; use a copy with the routeA PREV_* checks"; exit 3; }
  BT0=$(curl -sS -K <(printf 'user = "wires-publisher:%s"\n' "$(head -1 "$A/bot.token")") \
    "https://forge.bluejungle.net/v2/token?service=container_registry&scope=repository:$REPO:pull" | jq -r '.token // empty')
  [ -n "$BT0" ] || { echo "STOP no registry bearer for the tag-list check"; exit 3; }
  TL=$(curl -sS -o /dev/null -w '%{http_code}' -K <(printf 'header = "Authorization: Bearer %s"\n' "$BT0") \
    "https://forge.bluejungle.net/v2/$REPO/tags/list"); BT0=""
  echo "registry tag list $REPO: HTTP $TL (must be 404)" | tee -a "$E/pre-$TS.txt"
  [ "$TL" = 404 ] || { echo "STOP registry already knows $REPO (tag list HTTP $TL)"; exit 3; }
  "$P" manifest push --all --authfile "$AUTH" --digestfile "$E/digest-$TS.txt" "$SRC" "$DST" > "$E/push-$TS.log" 2>&1
  GOT=$(cat "$E/digest-$TS.txt"); echo "pushed index $GOT"
  [ "$GOT" = "$WANT" ] || { echo "STOP digest mismatch (want $WANT)"; exit 4; }
  BT=$(curl -sS -K <(printf 'user = "wires-publisher:%s"\n' "$(head -1 "$A/bot.token")") \
    "https://forge.bluejungle.net/v2/token?service=container_registry&scope=repository:$REPO:pull" | jq -r '.token // empty')
  [ -n "$BT" ] || { echo "STOP no registry bearer"; exit 5; }
  get() { curl -sS -K <(printf 'header = "Authorization: Bearer %s"\n' "$BT") \
    -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
    "https://forge.bluejungle.net/v2/$REPO/manifests/$1" > "$2"; }
  get "$WANT" "$E/readback-index-$TS.json"
  get "$WANT_AMD" "$E/readback-amd64-$TS.json"
  BT=""
  jq -c '[.manifests[] | {a: .platform.architecture, d: .digest}]' "$E/readback-index-$TS.json"
  for x in "index $WANT" "amd64 $WANT_AMD"; do
    set -- $x; Hh="sha256:$(shasum -a 256 "$E/readback-$1-$TS.json" | cut -c1-64)"
    if [ "$Hh" = "$2" ]; then echo "readback $1 hash OK $Hh"; else echo "readback $1 hash MISMATCH got $Hh want $2"; fi
  done | tee "$E/readback-hashes-$TS.txt"
  grep -q MISMATCH "$E/readback-hashes-$TS.txt" && { echo "STOP read-back hash mismatch"; exit 6; }
  jq -e --arg a "$WANT_AMD" '(.manifests|length)==1 and .manifests[0].digest==$a and .manifests[0].platform.architecture=="amd64"' \
    "$E/readback-index-$TS.json" >/dev/null || { echo "STOP index children differ"; exit 7; }
  DC="$A/$VER-docker"; mkdir -p "$DC"; cp "$AUTH" "$DC/config.json"; chmod 600 "$DC/config.json"
  DOCKER_CONFIG="$DC" "$CR" validate --remote "forge.bluejungle.net/$REPO@$WANT_AMD" > "$E/pull-amd64-$TS.txt" 2>&1 || { cat "$E/pull-amd64-$TS.txt"; echo "STOP full pull failed"; exit 8; }
  CFG=$(DOCKER_CONFIG="$DC" "$CR" manifest "forge.bluejungle.net/$REPO@$WANT_AMD" | jq -r .config.digest)
  echo "pull amd64 $WANT_AMD crane validate rc 0, config $CFG" | tee -a "$E/pull-amd64-$TS.txt"
  [ "$CFG" = "$CFG_AMD" ] || { echo "STOP config $CFG != built $CFG_AMD"; exit 9; }
  IDX=$(DOCKER_CONFIG="$DC" "$CR" digest "forge.bluejungle.net/$REPO:$TAG")
  echo "tag $TAG resolves to $IDX" | tee "$E/tag-$TS.txt"; [ "$IDX" = "$WANT" ] || { echo "STOP tag digest"; exit 10; }
  : > "$DC/config.json"
  { echo "# versions after $TS"; "$BOT" GET '/api/v1/packages/wires-publisher?type=container' | sed '$d' | jq -c '[.[] | {name, version, created_at}]'; } | tee "$E/versions-after-$TS.txt"
  echo "OK print3d on forge: $REPO:$TAG@$WANT (evidence $E/*-$TS.*)"
}

case "${1:-}" in index|push) "$1" ;; *) echo "usage: $0 index|push"; exit 64;; esac
