#!/usr/bin/env bash
# chg-2026-12-07-009 steps 2-4: Mini disk before macOS 27 (tsk-2026-10-23-008).
# Removes data from the Mini that was archived to the Studio (vdhllmsrv01, ssh alias studio-host) on
# 2026-12-08 04:26Z with rsync -a (no --delete) into ~/team-archive/mini-20261208/ (write-once folder):
#   step 2  ~/backups/runner-clone-aside-20261012      (~0.55 GiB, set aside by the team in Oct)
#   step 3  ~/.cache/huggingface                        (~4.3 GiB; no Mini user: 0 of 255 files read in 14 d, last
#           2026-10-25; only Studio setups (studio-imagegen, studio-family-ai) reference HF, they use the Studio's
#           own HF cache or the archive copy)
#   step 4  the 21 ~/Code/scratch folders with mtime > 30 days (2.56 GiB); newer folders and loose files stay.
#           passkey-point*/pp-* are client work copies: on the Studio they stay only in the archive folder.
# Verified per folder 2026-12-08: rsync -a --checksum --dry-run --itemize-changes = 0 lines, file+entry counts equal;
# negative control (absent target) gave 4 lines. Evidence:
#   ~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-10-23-008/studio-verify-*.txt
# This script RE-VERIFIES each target against its Studio copy at run time and refuses (exit 3) if it differs.
# Literal paths only, case guard per path, no symlinks (AGR-121). Dry run by default; --apply deletes.
# Atlas runs --apply, not the engineer.
set -euo pipefail
A="team-archive/mini-20261208"
S="/Users/sheijden/Code/scratch"
TARGETS=(
  "/Users/sheijden/backups/runner-clone-aside-20261012"
  "/Users/sheijden/.cache/huggingface"
  "${S:?}/2026-10-18" "${S:?}/codex-probe-2026-10-23" "${S:?}/ghe-v3-2026-10-22" "${S:?}/larry-morning-2026-10-20"
  "${S:?}/larry-morning-2026-10-23" "${S:?}/ochtendrun-2026-10-21" "${S:?}/ochtendrun-2026-10-22"
  "${S:?}/passkey-point-2026-10-21" "${S:?}/passkey-point-2026-10-21-bootstrap" "${S:?}/passkey-point-2026-10-21-combined"
  "${S:?}/passkey-point-2026-10-21-displayname" "${S:?}/passkey-point-bundles-2026-10-21" "${S:?}/pp-a814-1104"
  "${S:?}/pp-atlas-1104" "${S:?}/pp-codex-1104" "${S:?}/pp-mut-2130" "${S:?}/pp-rebase-1104" "${S:?}/pp-ts-1f-1104"
  "${S:?}/pp-ts-base-1104" "${S:?}/pp-v5-2026-10-23" "${S:?}/pp-venv-1104"
)
mode="${1:-dry}"
df -k /System/Volumes/Data | tail -1 | awk '{printf "before: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
for t in "${TARGETS[@]}"; do
  case "$t" in
    /Users/sheijden/backups/runner-clone-aside-20261012) rd="$A" ;;
    /Users/sheijden/.cache/huggingface) rd="$A" ;;
    "$S"/2026-10-18|"$S"/codex-probe-2026-10-23|"$S"/ghe-v3-2026-10-22|"$S"/larry-morning-2026-10-20|\
    "$S"/larry-morning-2026-10-23|"$S"/ochtendrun-2026-10-21|"$S"/ochtendrun-2026-10-22|\
    "$S"/passkey-point-2026-10-21|"$S"/passkey-point-2026-10-21-bootstrap|"$S"/passkey-point-2026-10-21-combined|\
    "$S"/passkey-point-2026-10-21-displayname|"$S"/passkey-point-bundles-2026-10-21|"$S"/pp-a814-1104|\
    "$S"/pp-atlas-1104|"$S"/pp-codex-1104|"$S"/pp-mut-2130|"$S"/pp-rebase-1104|"$S"/pp-ts-1f-1104|\
    "$S"/pp-ts-base-1104|"$S"/pp-v5-2026-10-23|"$S"/pp-venv-1104) rd="$A/scratch" ;;
    *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;;
  esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  if [ ! -e "$t" ]; then echo "absent: $t"; continue; fi
  n="$(basename "$t")"
  d=$(rsync -a --checksum --dry-run --itemize-changes "$t" "studio-host:$rd/" 2>&1 | grep -vc '^$' || true)
  lf=$(find "$t" -type f | wc -l | tr -d ' '); rf=$(ssh -o BatchMode=yes studio-host "find $rd/$n -type f | wc -l" | tr -d ' ')
  if [ "$d" != "0" ] || [ "$lf" != "$rf" ]; then echo "REFUSED: $t differs from Studio copy (diff=$d files=$lf/$rf)" >&2; exit 3; fi
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: $t (${sz} kB, files=$lf)"
  else echo "would remove: $t (${sz} kB, studio diff=0 files=$lf/$rf)"; fi
done
df -k /System/Volumes/Data | tail -1 | awk '{printf "after: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
