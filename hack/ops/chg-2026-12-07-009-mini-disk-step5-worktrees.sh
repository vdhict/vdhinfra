#!/usr/bin/env bash
# chg-2026-12-07-009 step 5: Mini disk before macOS 27 (tsk-2026-10-23-008).
# Removes Atlas's CLEAN scratchpad worktrees of vdhinfra via `git worktree remove` (never --force), then prune.
# Selection measured 2026-12-08 ~04:30Z: working tree clean AND no commits ahead of upstream; detached HEADs
# (w0512/*, wt-fluxoom) are reachable from existing branches. Branch refs are kept; nothing committed is lost.
# Excluded (report only): dirty/broken wq141-flows-20261201T0654Z wt-b1f1-base wt-dry wt-pin2 wt-reconcile wt-sat
#   wt-wq226 wt-wq226-revert; unpushed commits wq242 wt-b1f1-green wt-connect-tls wt-kcfix.
# Locked worktrees (tsk-2026-12-06-301 A3 "active task, do not remove") are always skipped.
# Literal paths only (AGR-121). Dry run by default; --apply removes. Re-checks cleanliness per worktree at run time.
set -euo pipefail
R="/Users/sheijden/Code/homelab-migration/vdhinfra"
B="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
NAMES=(vdh-pin vdh-pin2 w0512/wt-s7-20261205T004556Z w0512/wt-w1-20261204T230810Z wq067-hestia wq212-intent-drain
  wq243-3-20261205 wq258 wq356-20261207 wt-autoupdate wt-b1f1 wt-b1f1-red wt-cf wt-dsm wt-f5 wt-fluxoom wt-main wt-nas
  wt-rv6 wt-wq259 wt-wq339 wt-wq368 wt-yl wt-z2m wt125)
mode="${1:-dry}"
df -k /System/Volumes/Data | tail -1 | awk '{printf "before: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
for n in "${NAMES[@]}"; do
  t="${B:?}/$n"
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  if [ ! -e "$t" ]; then echo "absent: $n"; continue; fi
  if git -C "$R" worktree list --porcelain | awk -v w="$t" '$1=="worktree"{c=($2==w)} c&&$1=="locked"{f=1} END{exit !f}'; then echo "SKIP locked: $n"; continue; fi
  if [ -n "$(git -C "$t" status --porcelain)" ]; then echo "SKIP dirty: $n"; continue; fi
  if git -C "$t" rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1 && [ -n "$(git -C "$t" log --oneline '@{u}..HEAD')" ]; then echo "SKIP unpushed: $n"; continue; fi
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then git -C "$R" worktree remove "$t"; [ -e "$t" ] && { echo "FAIL: still present $n" >&2; exit 1; }; echo "removed: $n (${sz} kB)"
  else echo "would remove: $n (${sz} kB)"; fi
done
if [ "$mode" = "--apply" ]; then git -C "$R" worktree prune -v; else git -C "$R" worktree prune -n -v; fi
df -k /System/Volumes/Data | tail -1 | awk '{printf "after: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
