#!/bin/bash
# usage: gh-app-gh.sh <gh args...>   e.g. gh-app-gh.sh pr create --head my-branch --title ... --body-file ...
# Runs gh with a short-lived GitHub App token, minted in memory the same way as gh-app-push.sh and never printed. For
# sessions where the login keychain is locked (ssh, launchd): gh then answers 401 although gh-app-refresh ran fine.
set -u
export PATH=$HOME/bin:/opt/homebrew/bin:/usr/bin:/bin
PL=$HOME/Library/LaunchAgents/com.sheijden.gh-app-refresh.plist
get(){ /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$PL" 2>/dev/null; }
ID=$(get GH_APP_ID); INST=$(get GH_APP_INSTALLATION_ID); KEY=$(get GH_APP_PRIVATE_KEY_FILE)
[ -n "$ID" ] || { echo "no app env" >&2; exit 2; }
case "${1:-} ${2:-}" in "auth "*) echo "refused: gh auth could print or store the token" >&2; exit 2;; esac
GH_TOKEN=$(gh-token generate --app-id "$ID" --installation-id "$INST" --key "$KEY" --token-only) || { echo "mint failed" >&2; exit 3; }
export GH_TOKEN
exec gh "$@"
