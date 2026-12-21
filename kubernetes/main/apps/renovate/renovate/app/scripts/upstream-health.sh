#!/usr/bin/env bash
# upstream-health entry (tsk-2026-12-21-120). The initContainer minted a 1 h installation token into /run/gh-token
# (emptyDir, medium Memory). It clones the repo read-only (shallow) and scans it; the same token lifts the GitHub API
# rate limit. No set -x: the token must never echo.
set -euo pipefail
test -s /run/gh-token/token || { echo "run.sh: no token from the initContainer" >&2; exit 1; }
T="$(cat /run/gh-token/token)"
AH="$(printf 'x-access-token:%s' "$T" | base64 -w0)"
rm -rf /tmp/repo
git -c credential.helper= -c "http.https://github.com/.extraheader=AUTHORIZATION: basic ${AH}" \
  clone --depth 1 --quiet https://github.com/vdhict/vdhinfra.git /tmp/repo 2>&1 | sed -E 's/AUTHORIZATION: basic [A-Za-z0-9+=\/]+/<hidden>/g'
GITHUB_TOKEN="$T" exec node /scripts/upstream-health.mjs --repo /tmp/repo/kubernetes --config /config/upstream-health.json
