#!/usr/bin/env bash
# chg-2026-10-23-003 one-off: empty ~/.team-trash/2026-10-24 early, on the Mini only (Larry OK 2026-10-30, handoff deffdea1;
# AGR-121: team-made temp data may go), before the macOS 27.2 update of 31-10. Same guards as the -20261027 sibling.
# team-made temp data may go). Run on Fri 30-10 after the Studio 27.2 install has started.
# The folder holds only team caches and one finished scratch folder:
#   charta-vlag-2026-10-24 npm-_npx trivy
# Refuses if the folder holds anything else, or if it is not on this Mac.
#   chg-2026-10-23-003-empty-trash-20261027.sh [--yes]     (without --yes: dry run, lists what would go)
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
T="/Users/sheijden/.team-trash/2026-10-24"
EXPECTED="charta-vlag-2026-10-24 npm-_npx trivy"

[ "$(scutil --get LocalHostName)" = vdhmini01 ] || { echo "refused: not vdhmini01"; exit 2; }
P="/Users/sheijden/.team-trash"
[ -d "$P" ] && [ ! -L "$P" ] || { echo "refused: $P missing or a symlink"; exit 2; }   # Argus F1
[ -d "$T" ] && [ ! -L "$T" ] || { echo "refused: $T missing or a symlink"; exit 2; }
# Argus F3: exactly 3 entries, each a real directory, names as expected.
[ "$(ls -A "$T" | wc -l | tr -d ' ')" = 3 ] || { echo "refused: not exactly 3 entries"; exit 2; }
for n in $EXPECTED; do [ -d "$T/$n" ] && [ ! -L "$T/$n" ] || { echo "refused: $n missing or not a real directory"; exit 2; }; done
found=$(ls -A "$T" | sort | paste -sd' ' -)
[ "$found" = "$EXPECTED" ] || { echo "refused: contents differ: [$found]"; exit 2; }

free() { df -k /System/Volumes/Data | tail -1 | awk '{printf "%d%% %.1fGiB", $4*100/$2, $4/1048576}'; }
before=$(free)
echo "would remove: $T ($found); free now $before"
[ "${1:-}" = --yes ] || exit 0

/bin/rm -rfx -- "${T:?}"   # Argus F2: -x, never cross a mount point
after=$(free)
echo "removed $T; free $before -> $after"
(cd "$REPO" && ./ops/ops change event chg-2026-10-23-003 executed --actor infra-ops \
  --payload "{\"step\":\"empty team-trash 2026-10-24 early\",\"summary\":\"removed ~/.team-trash/2026-10-24 ($found), Larry OK 30-10; free $before -> $after\"}" >/dev/null) \
  || echo "WARNING: ops change event failed; log it by hand"   # Argus F4
