#!/bin/bash
# usage: ghpush.sh <repo-dir> <git push args...>  ; mints short-lived GitHub App token in memory, never printed
set -u
export PATH=$HOME/bin:/opt/homebrew/bin:/usr/bin:/bin
PL=$HOME/Library/LaunchAgents/com.sheijden.gh-app-refresh.plist
get(){ /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:$1" "$PL" 2>/dev/null; }
export GH_APP_ID=$(get GH_APP_ID) GH_APP_INSTALLATION_ID=$(get GH_APP_INSTALLATION_ID) GH_APP_PRIVATE_KEY_FILE=$(get GH_APP_PRIVATE_KEY_FILE)
[ -n "$GH_APP_ID" ] || { echo "no app env"; exit 2; }
T=$(gh-token generate --app-id "$GH_APP_ID" --installation-id "$GH_APP_INSTALLATION_ID" --key "$GH_APP_PRIVATE_KEY_FILE" --token-only) || { echo "mint failed"; exit 3; }
echo "token minted, length ${#T}"
D=$1; shift
cd "$D" || exit 4
AH=$(printf 'x-access-token:%s' "$T" | base64)
git -c credential.helper= -c "http.https://github.com/.extraheader=AUTHORIZATION: basic $AH" "$@" 2>&1 | sed -E 's/AUTHORIZATION: basic [A-Za-z0-9+=\/]+/<hidden>/g' | tail -5
rc=${PIPESTATUS[0]}
echo "git exit $rc"
exit $rc
