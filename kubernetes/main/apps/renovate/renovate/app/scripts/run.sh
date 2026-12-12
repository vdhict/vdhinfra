#!/usr/bin/env bash
# Self-hosted Renovate entry (tsk-2026-11-20-933, F1, Argus C2). The initContainer minted a 1 h, narrowed token
# into /run/gh-token (emptyDir, medium Memory); this container never sees the App private key. The token goes to
# Renovate via the environment only (Renovate masks it in its log). No set -x: the token must never echo.
set -euo pipefail
test -s /run/gh-token/token || { echo "run.sh: no token from the initContainer" >&2; exit 1; }
RENOVATE_TOKEN="$(cat /run/gh-token/token)"
export RENOVATE_TOKEN
exec renovate
