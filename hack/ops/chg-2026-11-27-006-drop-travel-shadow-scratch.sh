#!/bin/sh
# chg-2026-11-27-006 (wq-132): free disk on vdhmini01 by deleting Atlas's own finished travel-vdh shadow-run scratch dirs.
# Targets: tv-b98, tv-0e4, tv-d33, tv-c83, tv-056 in this session's scratchpad (runs b98eae4, 0e4a7d4, d33085b,
# c8383dd, 0560ded on 2026-11-26; results are on the PVC and in evidence). Own temp data (AGR-130); delete via script
# per AGR-121. Literal paths only; refuses anything else. Prints sizes and counts only, never file names or content.
set -eu
BASE="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
for N in tv-b98 tv-0e4 tv-d33 tv-c83 tv-056; do
  T="$BASE/$N"
  case "$T" in
    "$BASE"/tv-b98|"$BASE"/tv-0e4|"$BASE"/tv-d33|"$BASE"/tv-c83|"$BASE"/tv-056) ;;
    *) echo "refuse: unexpected target" >&2; exit 2 ;;
  esac
  [ -d "$T" ] || { echo "skip $N: absent"; continue; }
  echo "$N before: $(du -sh "$T" | cut -f1)"
  rm -rf -- "$T"
  [ ! -e "$T" ] && echo "$N deleted"
done
df -h /System/Volumes/Data | tail -1
