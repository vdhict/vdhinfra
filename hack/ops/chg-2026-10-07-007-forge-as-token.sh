#!/usr/bin/env bash
# chg-2026-10-07-007 route A helper (Argus F10 moved into the repo; F11: refuses an empty or missing bot.token, so a 401 proof
# cannot be vacuous). Usage: forge-as-token.sh PATH... GET each path with $ROUTEA_WORK/auth/bot.token (header via a 0600 curl
# config, emptied in the EXIT trap). Prints "<path> -> <code>"; "<path> -> 000 (no bot.token)" when the token file is empty.
set -euo pipefail
umask 077
S=${ROUTEA_WORK:?set ROUTEA_WORK to the 0700 scratch work dir}
A="$S/auth"; H="$A/tok.hdr"
trap ': > "$H"' EXIT
if [ ! -s "$A/bot.token" ]; then for p in "$@"; do echo "$p -> 000 (no bot.token)"; done; exit 0; fi
printf 'header = "Authorization: token %s"\n' "$(head -1 "$A/bot.token" | tr -d '\n')" > "$H"
for p in "$@"; do
  c=$(curl -sS -o /dev/null -w '%{http_code}' -K "$H" -H 'Accept: application/json' "https://forge.bluejungle.net$p" || echo 000)
  echo "$p -> $c"
done
