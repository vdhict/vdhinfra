#!/usr/bin/env bash
# chg-2026-11-28-114 / chg-2026-11-26-002: purge plaintext family-cloud profile build folders
# left in Atlas's session scratchpad by the 30-11 plugin rollout (steps 1 and 3).
# They hold decrypted profile content (SOUL etc.), so they must not linger.
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
SCR="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=(
  "${SCR:?}/fc-dlv-s1b"
  "${SCR:?}/fc-dlv-s3"
  "${SCR:?}/trash/fc-dlv-s1-failed"
)
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in
    "$SCR"/fc-dlv-s1b|"$SCR"/fc-dlv-s3|"$SCR"/trash/fc-dlv-s1-failed) ;;
    *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;;
  esac
  if [ ! -e "$t" ]; then echo "absent: $t"; continue; fi
  n=$(find "$t" -type f | wc -l | tr -d ' ')
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$t"
    [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }
    echo "removed: $t ($n files)"
  else
    echo "would remove: $t ($n files)"
  fi
done
