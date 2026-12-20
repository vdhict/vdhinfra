#!/bin/bash
# wq-342: the ONLY way to write the ops change/incident log from a workstation (logic + Argus C1-C5 in opslog.py).
#   setup once:  git -C ~/Code/homelab-migration/vdhinfra worktree add --detach ~/Code/homelab-migration/vdhinfra-opslog origin/main
#   use:         ~/Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh change new <resource> <risk> --actor infra-ops --summary "..."
# Env: OPSLOG_WT (worktree path), OPSLOG_NOPUSH=1 (commit only), OPSLOG_BOT_NAME.
# wq-406: night/launchd/cron callers may lack the mise shims; add them so gitleaks is found (still fail-closed if absent).
command -v gitleaks >/dev/null 2>&1 || PATH="$PATH:$HOME/.local/share/mise/shims:/opt/homebrew/bin"
# C6: gh-token (GitHub App push route) lives in ~/bin or homebrew; a launchd/ssh PATH lacks both.
PATH="$PATH:$HOME/bin:/opt/homebrew/bin"
export PATH
exec python3 -I "$(cd "$(dirname "$0")" && pwd)/opslog.py" "$@"
