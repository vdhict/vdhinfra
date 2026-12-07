#!/usr/bin/env bash
# Mini disk at 9% free (07-12 21:4x, 20.6 GiB) before the macOS 27 download (~17 GB, chg-2026-12-07-009).
# Removes only REGENERABLE build artefacts from Atlas's own session scratchpad (07-12 builds); evidence of these
# builds is already in ~/backups/vdhinfra-private-20261206/ops/evidence/. No owner data, no config, no keys.
#   wires-ctx     wires image build context + oci layouts (v13/v14)   ~4.0G
#   wq292         grype DB fallback build workdir                      ~3.8G
#   trivy-cache   trivy vulnerability DB cache                         ~1.8G
#   out           runner image oci tarballs                            ~1.4G
#   dl-prom-20261207, promdl   prometheus/alertmanager tool downloads  ~1.0G
#   dl-eso-img    image manifest download                              ~0.4G
#   venv-ortho    python venv for ortho tests                          ~0.3G
#   pub           runner publish layout                                ~0.2G
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
B="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=("${B:?}/wires-ctx" "${B:?}/wq292" "${B:?}/trivy-cache" "${B:?}/out" "${B:?}/dl-prom-20261207" "${B:?}/promdl" "${B:?}/dl-eso-img" "${B:?}/venv-ortho" "${B:?}/pub")
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in "$B"/wires-ctx|"$B"/wq292|"$B"/trivy-cache|"$B"/out|"$B"/dl-prom-20261207|"$B"/promdl|"$B"/dl-eso-img|"$B"/venv-ortho|"$B"/pub) ;;
    *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;; esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  if [ ! -e "$t" ]; then echo "absent: $t"; continue; fi
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: ${t#$B/} (${sz} kB)"
  else echo "would remove: ${t#$B/} (${sz} kB)"; fi
done
df -k /System/Volumes/Data | tail -1 | awk '{printf "mini free %.1f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
