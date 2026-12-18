#!/usr/bin/env bash
# RETIRED by wq-451 (Argus wq-451 review C1, chg-2026-12-17-018): it deployed/reverted the K2 child allowlist, which
# wq-451 removes. Use hack/ops/wq-451-canary.sh --deploy (same wait-for-Flux, auto-revert and adult re-checks).
# Pre-wq-451 version: git show 2f17f7c3:hack/ops/tsk-2026-12-11-204-k2-canary-rollback.sh
echo "retired: use hack/ops/wq-451-canary.sh --deploy (WQ451_COMMITS, REVERT_REPO)" >&2
exit 2
