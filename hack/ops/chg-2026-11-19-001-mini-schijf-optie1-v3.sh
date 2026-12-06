#!/usr/bin/env bash
# chg-2026-11-19-001 v3 (wq-176, Argus C4 of chg-2026-11-28-103): Mini disk option 1, same three paths as v1/v2.
# Irreversibly deletes three of Sander's data sets on vdhmini01 (named stop 3), so it runs ONLY after pka-approve
# verify.log ACCEPT for this version's proposal hash, or with Sander interactively present. A relay is not enough.
#   ~/Library/Application Support/Claude/vm_bundles                         (~11G, Claude.app VM bundle)
#   ~/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF          (~4.4G, public model)
#   ~/.lmstudio/extensions                                                   (~3.5G, LM Studio runtimes)
# All three can be downloaded again by their app (that is the rollback); nothing else is touched.
#
# Why v3: v2 quit Claude.app by AppleEvent and sent SIGTERM to LM Studio. That conflicts with the rule that agents
# never quit, kill or signal Claude.app, LM Studio or Ollama (Argus C4, 2026-12-01). v3 changes ONLY the app step:
#   THE OWNER quits Claude.app and LM Studio himself (menu Quit, incl. LM Studio's menu-bar "Quit" so its local
#   service stops too). This script never sends an AppleEvent, a signal or `lms` command, never reopens an app.
#   If any Claude.app or LM Studio process is still running, it ABORTS before touching anything.
#   Afterwards the owner reopens LM Studio (and Claude.app when he wants it) himself.
#
#   chg-2026-11-19-001-mini-schijf-optie1-v3.sh [--dry-run|execute]
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-19-001
MODE=${1:---dry-run}
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
free() { df -g /System/Volumes/Data | awk 'NR==2{printf "%s GiB free (%s used)", $4, $5}'; }
# Any process from either app bundle, including helpers and the LM Studio local service. Read-only (pgrep).
running() {
  local r=""
  pgrep -f '/Claude\.app/' >/dev/null 2>&1 && r+="Claude.app "
  pgrep -f '/LM Studio\.app/|\.lmstudio/(bin|\.internal)/' >/dev/null 2>&1 && r+="LM-Studio "
  printf '%s' "$r"
}

paths=("$HOME/Library/Application Support/Claude/vm_bundles"
       "$HOME/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF"
       "$HOME/.lmstudio/extensions")

echo "before: $(free)"
for p in "${paths[@]}"; do echo "  $(du -sh "$p" 2>/dev/null | cut -f1 || echo absent)  $p"; done
r=$(running); echo "  still running (owner must quit these himself first): ${r:-none}"
[[ "$MODE" == --dry-run ]] && { echo "dry run: nothing changed"; exit 0; }
[[ "$MODE" == execute ]] || { echo "usage: $0 [--dry-run|execute]" >&2; exit 64; }

[[ -z "$r" ]] || { echo "ABORT: still running: $r- the owner quits them himself; nothing deleted, nothing quit" >&2; exit 1; }

for p in "${paths[@]}"; do
  [[ -e "$p" ]] || continue
  r=$(running); [[ -z "$r" ]] || { echo "ABORT: $r started again during the run; stopped before $p" >&2; exit 1; }
  rm -rf -- "${p:?}"
done

bad=0
for p in "${paths[@]}"; do [[ -e "$p" ]] && { echo "  FAIL still present: $p"; bad=1; } || echo "  gone: $p"; done
after=$(free)
echo "after: $after"
echo "owner: reopen LM Studio (and Claude.app when wanted) yourself"
if [[ $bad -eq 0 ]]; then
  event executed "{\"step\":\"mini disk option 1 v3: three data sets deleted (apps quit by owner)\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"
else
  event failed "{\"step\":\"mini disk option 1 v3\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"; exit 1
fi
