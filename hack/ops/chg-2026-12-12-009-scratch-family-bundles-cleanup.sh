#!/usr/bin/env bash
# chg-2026-12-12-009 / chg-2026-11-17-011: remove decrypted family-ai bundles (profile SOULs, plugins) that the
# C5-rest + test-kind rollout of 12-12 left (plus the family-ai-cluster clones/tars) in Atlas's session scratchpad. Family material: never kept outside the pods.
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
B="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad/c5"
TARGETS=("${B:?}/deliv-p2" "${B:?}/deliv-p3" "${B:?}/deliv-tk" "${B:?}/old-p2" "${B:?}/old-p3" "${B:?}/old-tk" "${B:?}/fac-5546043" "${B:?}/fac-b306757" "${B:?}/fac-clone" "${B:?}/fac-clone.tar" "${B:?}/fac-clone2.tar" "${B:?}/src-5546043.tar" "${B:?}/deliv-tk2" "${B:?}/old-tk2" "${B:?}/deliv-tk3" "${B:?}/old-tk3" "${B:?}/deliv-tk4" "${B:?}/old-tk4" "${B:?}/deliv-r4" "${B:?}/deliv-tk5" "${B:?}/old-tk5" "${B:?}/deliv-tk6" "${B:?}/old-tk6" "${B:?}/deliv-p3r6" "${B:?}/old-p3r6" "${B:?}/deliv-tk7" "${B:?}/old-tk7")
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in "$B"/deliv-p2|"$B"/deliv-p3|"$B"/deliv-tk|"$B"/old-p2|"$B"/old-p3|"$B"/old-tk|"$B"/fac-5546043|"$B"/fac-b306757|"$B"/fac-clone|"$B"/fac-clone.tar|"$B"/fac-clone2.tar|"$B"/src-5546043.tar|"$B"/deliv-tk2|"$B"/old-tk2|"$B"/deliv-tk3|"$B"/old-tk3|"$B"/deliv-tk4|"$B"/old-tk4|"$B"/deliv-r4|"$B"/deliv-tk5|"$B"/old-tk5|"$B"/deliv-tk6|"$B"/old-tk6|"$B"/deliv-p3r6|"$B"/old-p3r6|"$B"/deliv-tk7|"$B"/old-tk7) ;; *) echo "REFUSED: $t" >&2; exit 2 ;; esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || { echo "absent: ${t#$B/}"; continue; }
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: $t" >&2; exit 1; }; echo "removed: ${t#$B/} (${sz} kB)"
  else echo "would remove: ${t#$B/} (${sz} kB)"; fi
done
