#!/usr/bin/env bash
# chg-2026-11-24-003 (v13c wake 03-12): Mini disk back above the plan's 15% minimum (measured 14.62% at go/no-go 02-12 20:0x).
# Removes FINISHED scratch work folders of Atlas's own session; evidence lives in the repo/backups:
#   live-office            step-2 office test files (step 2 validated 01-12, evidence chg-2026-11-28-114/42-47)
#   argus-t5b              Argus scratch clone (verdict argus-t5b-delta-20261201T205931Z written)
#   argus-idle-c1c3-114327 Argus scratch clone (verdict written)
#   dl-ollama-0.40.19      Ollama download (installed on the Studio 01-12, chg-2026-12-01-003; rollback uses the Studio's own 0.34.0)
#   pp-97eeb38             e2e build context (image built+signed, digests in evidence 161)
#   prom-dl                promtool download (re-downloadable)
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
SCR="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=(
  "${SCR:?}/live-office"
  "${SCR:?}/argus-t5b"
  "${SCR:?}/argus-idle-c1c3-114327"
  "${SCR:?}/dl-ollama-0.40.19"
  "${SCR:?}/pp-97eeb38"
  "${SCR:?}/prom-dl"
)
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in
    "$SCR"/live-office|"$SCR"/argus-t5b|"$SCR"/argus-idle-c1c3-114327|"$SCR"/dl-ollama-0.40.19|"$SCR"/pp-97eeb38|"$SCR"/prom-dl) ;;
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
