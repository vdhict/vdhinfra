#!/usr/bin/env bash
# RETIRED by wq-451 (Argus wq-451 review C1, chg-2026-12-17-018). The K2 canary asserted the two-host child
# allowlist (example.com -> 403 on 3132/3133/3136), which wq-451 removes. Its bearer-binding rows (K2 + C1 In-list)
# live on in hack/ops/wq-451-canary.sh; this name now runs that canary in check mode (no revert) so an old caller
# gets the current expectations instead of a false RED. Pre-wq-451 version: git show 2f17f7c3:hack/ops/tsk-2026-12-11-204-k2-canary.sh
exec bash "$(dirname "$0")/wq-451-canary.sh" --check
