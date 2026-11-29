#!/usr/bin/env bash
# chg-2026-11-20-100 / tsk-2026-11-20-949: roll the SHARED Action maak_document back from the merged line (4b6dcee7, b90ffbb) to v3
# (3ce89ee9, 29708a7) on profiel-1..4 = a PLAIN owui-document run from a clean 29708a7 checkout (Argus merged 185844Z R2).
# Do NOT use --terugdraaien-naar from b90ffbb (strips p4), NOT d49d5d2, NOT git revert -m 1.
# Mints a <=30 min in-pod admin JWT for the existing admin; env only, never printed.
set -u
WT=$HOME/.team-work/v3-949-29708a7; U=https://chat.bluejungle.net
[[ $(git -C "$WT" rev-parse HEAD) == 29708a75c736463675bccfc87b75bbc4f2536daa && -z $(git -C "$WT" status --porcelain) ]] || { echo "need clean 29708a7: git -C ~/Code/pka-wires/family-ai-cluster worktree add --detach $WT 29708a75c736463675bccfc87b75bbc4f2536daa"; exit 9; }
export OWUI_ADMIN_KEY="$(kubectl -n family-ai exec -i deploy/open-webui -c app -- env MIN=30 python -I -B - < "$(dirname "$0")/chg-2026-11-20-100-owui-mint.py" 2>/dev/null | sed -n 's/^OWUI_TOK://p')"
[[ -n $OWUI_ADMIN_KEY ]] || { echo "TOKEN MINT FAILED"; exit 8; }
cd "$WT" && python3 -I -B bin/owui-document --url $U; echo "rollback apply exit=$? $(date -u +%FT%TZ)"
python3 -I -B bin/owui-document --url $U --verify-only; echo "verify exit=$? (expect function 3ce89ee9, p1-p4 action + block)"
unset OWUI_ADMIN_KEY
