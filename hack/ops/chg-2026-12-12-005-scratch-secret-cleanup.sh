#!/usr/bin/env bash
# chg-2026-12-12-005 (track F, Argus C4): remove plaintext secret material from Atlas's session scratchpad.
#   agetest        decrypted etcd snapshot copy (all cluster Secrets) + restored member dir + throwaway test identity (C4 self-test)
#   talrender-now  Talos render with a plaintext talosconfig (admin client certificate)
#   tess  unread copy of a vault text file with a possible family name hit (Argus 6f25c46 review); never opened
#   r6b-canary  file-limits r6b canary scratch (chg-2026-12-16-027)
#   r6-canary  file-limits r6 canary scratch (chg-2026-12-16-025)
#   ca-rollout  decrypted p3 bundle copies of the cloud_attempt rollout (chg-2026-12-16-008)
#   r3/obs r3/fac r3/router r3/live-inner-SHA256SUMS pf3101.err  R3 watcher captures (flow metadata) + family-ai clone (chg-2026-12-16-008)
#   wq341  posture-scan Loki exports + gitleaks reports of the dedup work (chg-2026-12-16-016)
#   r3/deliv r3/live-p3.json r3/wt  decrypted p3 bundles + worktree of router R3 (chg-2026-12-16-008); r3/obs watcher kept
#   r2  decrypted family-ai bundles of the router R2 test-child rollout (chg-2026-12-16-007)
#   cloudoff-1612  decrypted family-ai bundles + a test-profile API key header (chg-2026-12-16-004)
#   tok            a used (expired) one-repo token file from 12-12 04:55 + helper
#   r6/real        Argus test render of the family-ai bundle with the real private term list (13-12, tsk-2026-12-11-204)
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
B="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
TARGETS=("${B:?}/agetest" "${B:?}/talrender-now" "${B:?}/r6/real" "${B:?}/r6/repo/data/kennis-prive-real7" "${B:?}/r6/repo/data/kennis-prive-real8" "${B:?}/tok" "${B:?}/cloudoff-1612" "${B:?}/r2" "${B:?}/r3/deliv" "${B:?}/r3/live-p3.json" "${B:?}/r3/wt" "${B:?}/wq341" "${B:?}/r3/obs" "${B:?}/r3/fac" "${B:?}/r3/router" "${B:?}/r3/live-inner-SHA256SUMS" "${B:?}/pf3101.err" "${B:?}/ca-rollout" "${B:?}/r6-canary" "${B:?}/r6b-canary" "${B:?}/tess")
mode="${1:-dry}"
for t in "${TARGETS[@]}"; do
  case "$t" in "$B"/agetest|"$B"/talrender-now|"$B"/r6/real|"$B"/r6/repo/data/kennis-prive-real7|"$B"/r6/repo/data/kennis-prive-real8|"$B"/tok|"$B"/cloudoff-1612|"$B"/r2|"$B"/r3/deliv|"$B"/r3/live-p3.json|"$B"/r3/wt|"$B"/wq341|"$B"/r3/obs|"$B"/r3/fac|"$B"/r3/router|"$B"/r3/live-inner-SHA256SUMS|"$B"/pf3101.err|"$B"/ca-rollout|"$B"/r6-canary|"$B"/r6b-canary|"$B"/tess) ;; *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;; esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || { echo "absent: ${t#$B/}"; continue; }
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: ${t#$B/} (${sz} kB)"
  else echo "would remove: ${t#$B/} (${sz} kB)"; fi
done
