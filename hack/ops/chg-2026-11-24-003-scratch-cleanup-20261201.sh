#!/usr/bin/env bash
# chg-2026-11-24-003 (v13c wake 02-12): free Mini disk above the plan's 15% minimum.
# Removes four FINISHED scratch work folders of Atlas's own session (no evidence originals; evidence lives in the repo):
#   wq226-k1b-2746e8c   teamregie image build context (image published + pinned, evidence in repo)
#   wq171               grype DB archive download + PoC (pin pushed, Argus R5 done)
#   argus-codex2-144054 Argus scratch probes (verdicts written to ops/evidence)
#   argus-f6-sim-075231 Argus F6 simulation clone (verdict written)
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
SCR="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=(
  "${SCR:?}/wq226-k1b-2746e8c"
  "${SCR:?}/wq171"
  "${SCR:?}/argus-codex2-144054"
  "${SCR:?}/argus-f6-sim-075231"
)
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in
    "$SCR"/wq226-k1b-2746e8c|"$SCR"/wq171|"$SCR"/argus-codex2-144054|"$SCR"/argus-f6-sim-075231) ;;
    *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;;
  esac
  if [ ! -e "$t" ]; then echo "absent: $t"; continue; fi
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$t"
    [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }
    echo "removed: $t (${sz} kB)"
  else
    echo "would remove: $t (${sz} kB)"
  fi
done
df -k /System/Volumes/Data | tail -1 | awk '{printf "mini free %.2f%%\n", $4*100/$2}'
