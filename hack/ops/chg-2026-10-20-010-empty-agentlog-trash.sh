#!/usr/bin/env bash
# chg-2026-10-20-010 one-off: empty ~/.team-trash/2026-10-27-c010-agentlog on the Mini (Argus qa_passed 2026-10-27
# 15:32:38Z point 7 and 16:37:56Z condition 8: copies of p3 agent/errors/OWUI log lines, and a 0600 curl config that
# holds the cloud API key in clear). Copies only; the originals stay in the pod / 1Password, so not an owner decision.
# Refuses unless the folder holds exactly the four expected regular files. Never prints file contents.
#   chg-2026-10-20-010-empty-agentlog-trash.sh [--yes]     (without --yes: dry run, lists what would go)
set -euo pipefail
REPO=/Users/sheijden/Code/homelab-migration/vdhinfra
P="/Users/sheijden/.team-trash"
T="$P/2026-10-27-c010-agentlog"
EXPECTED="ak.cfg.20261027T1623Z c010-c6-agentlog-window.txt c010-c6-errors-window.txt c010-c6-owui-window.txt"

[ "$(scutil --get LocalHostName)" = vdhmini01 ] || { echo "refused: not vdhmini01"; exit 2; }
[ -d "$P" ] && [ ! -L "$P" ] || { echo "refused: $P missing or a symlink"; exit 2; }
[ -d "$T" ] && [ ! -L "$T" ] || { echo "refused: $T missing or a symlink"; exit 2; }
[ "$(ls -A "$T" | wc -l | tr -d ' ')" = 4 ] || { echo "refused: not exactly 4 entries"; exit 2; }
for n in $EXPECTED; do [ -f "$T/$n" ] && [ ! -L "$T/$n" ] || { echo "refused: $n missing or not a regular file"; exit 2; }; done
found=$(ls -A "$T" | sort | paste -sd' ' -)
[ "$found" = "$EXPECTED" ] || { echo "refused: contents differ: [$found]"; exit 2; }

echo "would remove: $T ($found)"
[ "${1:-}" = --yes ] || exit 0

/bin/rm -rfx -- "${T:?}"
[ ! -e "$T" ] || { echo "ERROR: $T still exists"; exit 3; }
echo "removed $T"
(cd "$REPO" && ./ops/ops change event chg-2026-10-20-010 executed --actor infra-ops \
  --payload "{\"step\":\"empty agentlog trash (Argus condition)\",\"summary\":\"removed ~/.team-trash/2026-10-27-c010-agentlog ($found): log-line copies + 0600 curl config with the cloud key; read back absent\"}" >/dev/null) \
  || echo "WARNING: ops change event failed; log it by hand"
