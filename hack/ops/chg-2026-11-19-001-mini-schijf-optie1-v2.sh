#!/usr/bin/env bash
# chg-2026-11-19-001 = v2 of chg-2026-11-06-006 (tsk-2026-10-23-008, Larry 051709 route 2): Mini disk option 1, same three paths as v1.
# Irreversibly deletes three of Sander's data sets on vdhmini01 (named stop 3), so it runs ONLY after pka-approve
# verify.log ACCEPT for this version's proposal hash, or with Sander interactively present. A relay is not enough.
#   ~/Library/Application Support/Claude/vm_bundles                         (~11G, Claude.app VM bundle)
#   ~/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF          (~4.4G, public model)
#   ~/.lmstudio/extensions                                                   (~3.5G, LM Studio runtimes)
# All three can be downloaded again by their app (that is the rollback); nothing else is touched.
#
# Why v2: run 4 (19-11 00:17Z) showed LM Studio 0.4.28 with enableLocalService=true ignores the AppleEvent quit
# (no window, no log line); Claude.app quit fine. v2 changes ONLY how the apps are stopped and restarted:
#   LM Studio: `lms unload --all`, then AppleEvent quit (20 s), then if still running ONE SIGTERM to the main
#   LM Studio process (the standard termination request macOS sends at logout; Electron runs its quit flow).
#   Never SIGKILL. Still running 60 s later: ABORT, nothing deleted.
#   Abort after any app was quit: reopen the app(s) this script quit, so the Mini is back as it was.
#   Success: reopen LM Studio (it fetches its runtime again). Claude.app is not reopened (it would fetch the
#   bundle again); Sander or the next Cowork use starts it.
#
#   chg-2026-11-19-001-mini-schijf-optie1-v2.sh [--dry-run|execute]
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
CHG=chg-2026-11-19-001
LMS=$HOME/.lmstudio/bin/lms
MODE=${1:---dry-run}
event() { (cd "$REPO" && ./ops/ops change event "$CHG" "$1" --actor infra-ops --payload-json "$2" >/dev/null) || true; }
free() { df -g /System/Volumes/Data | awk 'NR==2{printf "%s GiB free (%s used)", $4, $5}'; }
tmo() { perl -e 'alarm shift; exec @ARGV' "$@"; }

paths=("$HOME/Library/Application Support/Claude/vm_bundles"
       "$HOME/.lmstudio/models/lmstudio-community/Qwen2.5-7B-Instruct-1M-GGUF"
       "$HOME/.lmstudio/extensions")

echo "before: $(free)"
for p in "${paths[@]}"; do echo "  $(du -sh "$p" 2>/dev/null | cut -f1 || echo absent)  $p"; done
echo "  running: Claude=$(pgrep -x Claude | tr '\n' ' ') LM Studio=$(pgrep -x 'LM Studio' | tr '\n' ' ')"
[[ "$MODE" == --dry-run ]] && { echo "dry run: nothing changed"; exit 0; }
[[ "$MODE" == execute ]] || { echo "usage: $0 [--dry-run|execute]" >&2; exit 64; }

quit=()
reopen_quit() { local a; for a in ${quit[@]+"${quit[@]}"}; do open -a "$a" && echo "  reopened $a"; done; }
abort() { echo "ABORT: $1; nothing deleted" >&2; reopen_quit; exit 1; }
gone_within() { local pat=$1 n=$2 i; for i in $(seq "$n"); do pgrep -xq "$pat" || return 0; sleep 1; done; return 1; }

# Claude.app: AppleEvent quit only (worked on 19-11 after the sandboxd fix).
if pgrep -xq Claude; then
  tmo 30 osascript -e 'quit app "Claude"' >/dev/null 2>&1 || true
  gone_within Claude 60 || abort "Claude did not quit within 60 s"
  quit+=(Claude); echo "  Claude quit"
fi

# LM Studio: unload, AppleEvent quit, then one SIGTERM to the main process. Never SIGKILL.
if pgrep -xq "LM Studio"; then
  [[ -x "$LMS" ]] && { tmo 30 "$LMS" unload --all >/dev/null 2>&1 || true; echo "  lms unload --all done"; }
  tmo 30 osascript -e 'quit app "LM Studio"' >/dev/null 2>&1 || true
  if gone_within "LM Studio" 20; then
    echo "  LM Studio quit (AppleEvent)"
  else
    pid=$(pgrep -x "LM Studio" | head -1)
    [[ -n "$pid" ]] && kill -TERM "$pid" && echo "  LM Studio ignored AppleEvent quit; sent SIGTERM once to pid $pid"
    gone_within "LM Studio" 60 || abort "LM Studio did not quit within 60 s after SIGTERM"
    echo "  LM Studio quit (SIGTERM)"
  fi
  quit+=("LM Studio")
fi

for p in "${paths[@]}"; do
  [[ -e "$p" ]] || continue
  rm -rf -- "${p:?}"
done

bad=0
for p in "${paths[@]}"; do [[ -e "$p" ]] && { echo "  FAIL still present: $p"; bad=1; } || echo "  gone: $p"; done
after=$(free)
echo "after: $after"
# Restart LM Studio only (Larry 051709); Claude.app stays closed.
if [[ " ${quit[*]-} " == *" LM Studio "* ]]; then open -a "LM Studio" && echo "  reopened LM Studio"; fi
if [[ $bad -eq 0 ]]; then
  event executed "{\"step\":\"mini disk option 1 v2: three data sets deleted\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"
else
  event failed "{\"step\":\"mini disk option 1 v2\",\"tsk\":\"tsk-2026-10-23-008\",\"free_after\":\"$after\"}"; exit 1
fi
