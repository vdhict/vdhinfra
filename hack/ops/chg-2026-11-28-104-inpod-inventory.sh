#!/bin/sh
# chg-2026-11-28-104 C1: runs INSIDE a Forgejo pod, read-only (git
# for-each-ref / rev-parse / symbolic-ref only). Drill: KEYSRC=file reads
# /tmp/drill.key; live: key arrives as the first stdin line (piped from the
# drill pod, never printed). Every org, repo and ref name is replaced by a
# keyed hash IN the pod; object ids (content hashes) are kept.
# Output: REF oh rh refh sha | TREE oh rh headrefh tree | COUNT ...
set -eu
# --- keyed hash (C1): HMAC-SHA256, key = per-drill 32 random bytes (hex) ---
hmac_init() {
  k=$1; while [ ${#k} -lt 128 ]; do k="${k}00"; done
  IPAD=""; OPAD=""; i=0
  while [ $i -lt 128 ]; do
    b=$(printf %s "$k" | cut -c$((i+1))-$((i+2)))
    IPAD="$IPAD$(printf %02x $((0x$b ^ 0x36)))"; OPAD="$OPAD$(printf %02x $((0x$b ^ 0x5c)))"
    i=$((i+2))
  done
}
hm() {
  inner=$( { printf %s "$IPAD" | xxd -r -p; printf %s "$1"; } | sha256sum | cut -c1-64)
  { printf %s "$OPAD" | xxd -r -p; printf %s "$inner" | xxd -r -p; } | sha256sum | cut -c1-${HLEN:-16}
}
# RFC 4231 case 2 self-test, then the real key
hmac_init 4a656665
[ "$(HLEN=64 hm "what do ya want for nothing?")" = 5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843 ] \
  || { echo "SELFTEST FAIL"; exit 1; }
echo "SELFTEST ok"
if [ "${KEYSRC:-stdin}" = file ]; then read -r KEY < /tmp/drill.key; else read -r KEY; fi
[ ${#KEY} -eq 64 ] || { echo "KEY missing/short"; exit 1; }
hmac_init "$KEY"; unset KEY
cd /data/git/gitea-repositories
n=0; r=0
for org in */; do
  o=${org%/}; oh=$(hm "$o")
  for repo in "$o"/*.git; do
    [ -d "$repo" ] || continue; n=$((n+1)); rh=$(hm "$repo")
    git -C "$repo" for-each-ref --format='%(refname) %(objectname)' | while read -r ref sha; do
      echo "REF $oh $rh $(hm "$ref") $sha"
    done
    hr=$(git -C "$repo" symbolic-ref -q HEAD || echo NOHEAD)
    t=$(git -C "$repo" rev-parse -q --verify 'HEAD^{tree}' 2>/dev/null || echo EMPTY)
    echo "TREE $oh $rh $(hm "$hr") $t"
  done
done
echo "COUNT repos=$n"
