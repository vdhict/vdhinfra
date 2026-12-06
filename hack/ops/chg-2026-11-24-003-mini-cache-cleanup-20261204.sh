#!/usr/bin/env bash
# chg-2026-11-24-003 (v13c wake Sat 05-12 00:05): Mini disk back above the plan's 15% minimum.
# Measured at go/no-go 04-12 20:07Z+1: 12.12% free (evidence 225), ~6.9 GB short.
# Removes only REGENERABLE user caches (tools re-download on next use); no data, no config, no keys:
#   grype                                   vulnerability DB cache (re-downloaded on next grype run)  ~3.5G
#   trivy                                   vulnerability DB cache (re-downloaded on next trivy run)  ~1.7G
#   com.anthropic.claudefordesktop.ShipIt   app updater download cache                                ~0.67G
#   com.automattic.beeper.desktop.ShipIt    app updater download cache                                ~0.40G
#   pip                                     pip wheel/http cache                                      ~0.38G
#   node-gyp                                node-gyp header cache                                     ~0.31G
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
C="/Users/sheijden/Library/Caches"
TARGETS=(
  "${C:?}/grype"
  "${C:?}/trivy"
  "${C:?}/com.anthropic.claudefordesktop.ShipIt"
  "${C:?}/com.automattic.beeper.desktop.ShipIt"
  "${C:?}/pip"
  "${C:?}/node-gyp"
)
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in
    "$C"/grype|"$C"/trivy|"$C"/com.anthropic.claudefordesktop.ShipIt|"$C"/com.automattic.beeper.desktop.ShipIt|"$C"/pip|"$C"/node-gyp) ;;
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
