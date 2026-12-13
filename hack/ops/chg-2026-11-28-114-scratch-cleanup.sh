#!/usr/bin/env bash
# chg-2026-11-28-114 (family chat link rule, TEST rounds 2-4): remove Heph's scratch material from Atlas's session scratchpad.
#   k1-0928 k1-05ef c5/k1-98df   bundle clones / K1 probe files of the link rule rounds
#   stage/r3                     staged worker release copy (round 3)
#   fx-f1-05ef fx-f1-05ef-v2     synthetic separator test images
#   c5/w3-98df                   W3 canary images + an unused session token file (mode 600)
#   c5/w4-98df                   W4 dry-run copy of the overlay
#   round 5 (ce4cd60): c5/deliv-ce4c (decrypted p3 bundle), c5/w3-ce4c, c5/k1-ce4c, stage/r5, stage/plus-*.txt, c5/old2.sh, c5/plus2.txt
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
B="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=("${B:?}/k1-0928" "${B:?}/k1-05ef" "${B:?}/c5/k1-98df" "${B:?}/stage/r3" "${B:?}/fx-f1-05ef" "${B:?}/fx-f1-05ef-v2" "${B:?}/c5/w3-98df" "${B:?}/c5/w4-98df" "${B:?}/c5/deliv-ce4c" "${B:?}/c5/w3-ce4c" "${B:?}/c5/k1-ce4c" "${B:?}/stage/r5" "${B:?}/stage/plus-05ef.txt" "${B:?}/stage/plus-0928.txt" "${B:?}/stage/plus-ce4c.txt" "${B:?}/stage/plus-lines.txt" "${B:?}/stage/plus-revert-ce4c.txt" "${B:?}/c5/old2.sh" "${B:?}/c5/plus2.txt")
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in "$B"/k1-0928|"$B"/k1-05ef|"$B"/c5/k1-98df|"$B"/stage/r3|"$B"/fx-f1-05ef|"$B"/fx-f1-05ef-v2|"$B"/c5/w3-98df|"$B"/c5/w4-98df|"$B"/c5/deliv-ce4c|"$B"/c5/w3-ce4c|"$B"/c5/k1-ce4c|"$B"/stage/r5|"$B"/stage/plus-05ef.txt|"$B"/stage/plus-0928.txt|"$B"/stage/plus-ce4c.txt|"$B"/stage/plus-lines.txt|"$B"/stage/plus-revert-ce4c.txt|"$B"/c5/old2.sh|"$B"/c5/plus2.txt) ;; *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;; esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || { echo "absent: ${t#$B/}"; continue; }
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: ${t#$B/} (${sz} kB)"
  else echo "would remove: ${t#$B/} (${sz} kB)"; fi
done
