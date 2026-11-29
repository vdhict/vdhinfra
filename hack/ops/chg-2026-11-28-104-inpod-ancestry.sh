#!/bin/sh
# chg-2026-11-28-104 C1: runs INSIDE the LIVE Forgejo pod, read-only
# (rev-parse, merge-base --is-ancestor, show -s). stdin: line 1 key (from the
# drill pod), line 2 S as epoch seconds, then "rh refh drill_sha|ABSENT live_sha|ABSENT".
# Writes nothing. Output per input: "rh refh ok|new|newold|gone|no".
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
read -r S
cd /data/git/gitea-repositories
idx=$(for repo in */*.git; do
  rh=$(hm "$repo")
  git -C "$repo" for-each-ref --format='%(refname)' | while read -r ref; do echo "$rh $(hm "$ref") $repo $ref"; done
done)
while read -r rh refh dsha lsha; do
  if [ "$lsha" = ABSENT ]; then echo "$rh $refh gone"; continue; fi
  line=$(printf '%s\n' "$idx" | awk -v a="$rh" -v b="$refh" '$1==a && $2==b {print $3" "$4; exit}')
  repo=${line%% *}; ref=${line#* }
  [ -n "$line" ] || { echo "$rh $refh no"; continue; }
  if [ "$dsha" = ABSENT ]; then
    ct=$(git -C "$repo" show -s --format=%ct "$ref^{commit}" 2>/dev/null || echo 0)
    if [ "$ct" -ge "$S" ]; then echo "$rh $refh new"; else echo "$rh $refh newold"; fi
    continue
  fi
  if git -C "$repo" merge-base --is-ancestor "$dsha" "$lsha" 2>/dev/null; then echo "$rh $refh ok"; else echo "$rh $refh no"; fi
done
