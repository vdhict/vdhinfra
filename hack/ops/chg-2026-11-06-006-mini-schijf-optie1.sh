#!/usr/bin/env bash
# chg-2026-11-06-006 (tsk-2026-10-23-008, Larry 224803): Mini disk option 1. Irreversibly deletes three of Sander's
# data sets on vdhmini01 (named stop 3), so it runs ONLY after pka-approve verify.log ACCEPT for this chg's proposal
# hash, or with Sander interactively present. A relay is not enough.
#   ~/Library/Application Support/Claude/vm_bundles                         (~10G, Claude.app VM bundle)
#   ~/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF          (~4.4G, public model)
#   ~/.lmstudio/extensions                                                   (~3.2G, LM Studio runtimes)
# All three can be downloaded again by their app (that is the rollback); nothing else is touched.
#
#   chg-2026-11-06-006-mini-schijf-optie1.sh [--dry-run|execute]
# execute: quit Claude.app and LM Studio gracefully (never kill; abort if they do not quit in 60 s), delete the three
# paths, read back that they are gone and the free space. Claude.app is not reopened (it would fetch the bundle again).
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-06-006
MODE=${1:---dry-run}
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
free() { df -g /System/Volumes/Data | awk 'NR==2{printf "%s GiB free (%s used)", $4, $5}'; }

paths=("$HOME/Library/Application Support/Claude/vm_bundles"
       "$HOME/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF"
       "$HOME/.lmstudio/extensions")

echo "before: $(free)"
for p in "${paths[@]}"; do echo "  $(du -sh "$p" 2>/dev/null | cut -f1 || echo absent)  $p"; done
[[ "$MODE" == --dry-run ]] && { echo "dry run: nothing changed"; exit 0; }
[[ "$MODE" == execute ]] || { echo "usage: $0 [--dry-run|execute]" >&2; exit 64; }

quit_app() {
  local app=$1 pat=$2 i
  pgrep -xq "$pat" || return 0
  osascript -e "quit app \"$app\"" >/dev/null 2>&1 || true
  for i in $(seq 60); do pgrep -xq "$pat" || { echo "  $app quit"; return 0; }; sleep 1; done
  echo "ABORT: $app did not quit within 60 s; nothing deleted" >&2; exit 1
}
quit_app Claude Claude
quit_app "LM Studio" "LM Studio"

for p in "${paths[@]}"; do
  [[ -e "$p" ]] || continue
  rm -rf -- "${p:?}"
done

bad=0
for p in "${paths[@]}"; do [[ -e "$p" ]] && { echo "  FAIL still present: $p"; bad=1; } || echo "  gone: $p"; done
after=$(free)
echo "after: $after"
if [[ $bad -eq 0 ]]; then
  event executed "{\"step\":\"mini disk option 1: three data sets deleted\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"
else
  event failed "{\"step\":\"mini disk option 1\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"; exit 1
fi
