#!/usr/bin/env bash
# Self-hosted Renovate entry (tsk-2026-11-20-933, F1). Mints a 1 h installation token, hands it to Renovate via
# the environment only (Renovate masks it in its log), then execs Renovate. No set -x: the token must never echo.
set -euo pipefail
RENOVATE_TOKEN="$(node /scripts/gh-app-token.mjs)"
export RENOVATE_TOKEN
exec renovate
