#!/bin/bash
# wq-342: the ONLY way to write the ops change/incident log from a workstation (logic + Argus C1-C5 in opslog.py).
#   setup once:  git -C ~/Code/homelab-migration/vdhinfra worktree add --detach ~/Code/homelab-migration/vdhinfra-opslog origin/main
#   use:         ~/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh change new <resource> <risk> --actor infra-ops --summary "..."
# Env: OPSLOG_WT (worktree path), OPSLOG_NOPUSH=1 (commit only), OPSLOG_BOT_NAME.
exec python3 -I "$(cd "$(dirname "$0")" && pwd)/opslog.py" "$@"
