#!/usr/bin/env bash
# chg-2026-10-23-003 one-off: empty ~/.team-trash/2026-10-27 early, on the Mini only (Larry OK 2026-10-27, AGR-121:
# team-made temp data may go). Run on Fri 30-10 after the Studio 27.2 install has started.
# The folder holds only Atlas's finished scratch build folders, moved there 2026-10-27T04:27:08Z:
#   build-v10 ppgates h0225 h0225-mut c25002 trivy v9-build
# Refuses if the folder holds anything else, or if it is not on this Mac. The 24-10 folder stays on the guard's clock.
#   chg-2026-10-23-003-empty-trash-20261027.sh [--yes]     (without --yes: dry run, lists what would go)
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
T="/Users/sheijden/.team-trash/2026-10-27"
EXPECTED="build-v10 c25002 h0225 h0225-mut ppgates trivy v9-build"

[ "$(scutil --get LocalHostName)" = vdhmini01 ] || { echo "refused: not vdhmini01"; exit 2; }
P="/Users/sheijden/.team-trash"
[ -d "$P" ] && [ ! -L "$P" ] || { echo "refused: $P missing or a symlink"; exit 2; }   # Argus F1
[ -d "$T" ] && [ ! -L "$T" ] || { echo "refused: $T missing or a symlink"; exit 2; }
# Argus F3: exactly 7 entries, each a real directory, names as expected.
[ "$(ls -A "$T" | wc -l | tr -d ' ')" = 7 ] || { echo "refused: not exactly 7 entries"; exit 2; }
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
  --payload "{\"step\":\"empty team-trash 2026-10-27 early\",\"summary\":\"removed ~/.team-trash/2026-10-27 ($found), Larry OK 27-10; free $before -> $after\"}" >/dev/null) \
  || echo "WARNING: ops change event failed; log it by hand"   # Argus F4
