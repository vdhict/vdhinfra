#!/usr/bin/env bash
# chg-2026-11-24-003 (v13c wake Sat 05-12 00:05): extra margin above the 15% disk minimum.
# S0 (evidence 227) measured 15.09% and slowly dropping (15.12 -> 15.11 -> 15.09 since 20:10 local).
# Removes only the regenerable Chrome/Google cache (~0.8G); no profile data, no cookies, no config:
#   /Users/sheijden/Library/Caches/Google   browser HTTP/code cache (Chrome profile data lives in Application Support, untouched)
# Literal path only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
C="/Users/sheijden/Library/Caches"
T="${C:?}/Google"
case "$T" in "$C"/Google) ;; *) echo "REFUSED: unexpected target $T" >&2; exit 2 ;; esac
mode="${1:-dry}"
if [ ! -e "$T" ]; then echo "absent: $T"
else
  sz=$(du -sk "$T" | cut -f1)
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$T"
    [ -e "$T" ] && { echo "FAIL: still present $T" >&2; exit 1; }
    echo "removed: $T (${sz} kB)"
  else
    echo "would remove: $T (${sz} kB)"
  fi
fi
df -k /System/Volumes/Data | tail -1 | awk '{printf "mini free %.2f%%\n", $4*100/$2}'
