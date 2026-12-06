#!/usr/bin/env bash
# chg-2026-10-23-003 one-off: prune the timestamped scratch folders in ~/.cache/chg-2026-10-20-010 on the Mini
# (Larry OK 2026-10-30, handoff deffdea1; AGR-121: team-made temp data may go), before the macOS 27.2 update of 31-10.
# The cutoff job (net.vdhict.chg-2026-10-20-010-cutoff) leaves one fai-/render-/wt-<ts> set per night and never
# removes it; golive-/go-session-/finalize-ws-<ts> are finished runs.
# Keeps: the two registered worktrees fai-cutoff-wt and fai-cutoff-wt-v0225, anything whose name does not match the
# pattern, and every folder whose name timestamp is from the last 2 days. Removes only real directories (no symlinks).
#   chg-2026-10-23-003-prune-c010-cache.sh [--yes]     (without --yes: dry run, lists counts)
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
C="/Users/sheijden/.cache/chg-2026-10-20-010"
RE='^(fai|render|wt|golive|go-session|finalize-ws)-([0-9]{8})T[0-9]{6}Z(-rollback-dry-run)?$'

[ "$(scutil --get LocalHostName)" = vdhmini01 ] || { echo "refused: not vdhmini01"; exit 2; }
[ -d "$C" ] && [ ! -L "$C" ] || { echo "refused: $C missing or a symlink"; exit 2; }
for k in fai-cutoff-wt fai-cutoff-wt-v0225; do [ -d "$C/$k" ] || { echo "refused: live worktree $k missing"; exit 2; }; done
keep_from=$(date -v-2d +%Y%m%d)

free() { df -k /System/Volumes/Data | tail -1 | awk '{printf "%d%% %.1fGiB", $4*100/$2, $4/1048576}'; }
before=$(free)
go=(); kept=0
for d in "$C"/*; do
  b=${d##*/}
  if [[ "$b" =~ $RE ]] && [ -d "$d" ] && [ ! -L "$d" ] && [[ "${BASH_REMATCH[2]}" < "$keep_from" ]]; then
    go+=("$d")
  else
    kept=$((kept+1))
  fi
done
echo "would remove ${#go[@]} folders, keep $kept (incl. fai-cutoff-wt, fai-cutoff-wt-v0225, names from $keep_from on); free now $before"
[ "${1:-}" = --yes ] || exit 0
[ "${#go[@]}" -gt 0 ] || { echo "nothing to remove"; exit 0; }

for d in "${go[@]}"; do /bin/rm -rfx -- "${d:?}"; done   # -x: never cross a mount point
after=$(free)
echo "removed ${#go[@]} folders from $C; free $before -> $after"
(cd "$REPO" && ./ops/ops change event chg-2026-10-23-003 executed --actor infra-ops \
  --payload "{\"step\":\"prune c010 cache\",\"summary\":\"removed ${#go[@]} timestamped scratch folders older than $keep_from from ~/.cache/chg-2026-10-20-010, kept $kept; free $before -> $after\"}" >/dev/null) \
  || echo "WARNING: ops change event failed; log it by hand"
