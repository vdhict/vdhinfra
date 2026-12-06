#!/usr/bin/env bash
# chg-2026-10-07-007 route A helper (Argus F10: moved from the scratchpad into the repo before v11; = 65-v10-routeA-helper-forge-as-bot.sh
# except the work dir comes from ROUTEA_WORK). Usage: forge-as-bot.sh METHOD PATH [JSON-BODY]. Basic auth as wires-publisher with
# $ROUTEA_WORK/auth/bot.pass via a 0600 curl config that is emptied in the EXIT trap. Prints the body, then "HTTP <code>". Never the password.
set -euo pipefail
umask 077
S=${ROUTEA_WORK:?set ROUTEA_WORK to the 0700 scratch work dir}
A="$S/auth"; C="$A/bot.curlcfg"
trap ': > "$C"' EXIT
[ -s "$A/bot.pass" ] || { echo "no bot.pass"; echo "HTTP 000"; exit 0; }
printf 'user = "wires-publisher:%s"\n' "$(head -1 "$A/bot.pass" | tr -d '\n')" > "$C"
M=$1; P=$2; shift 2
if [ $# -ge 1 ]; then
  curl -sS -K "$C" -X "$M" -H 'Content-Type: application/json' -H 'Accept: application/json' --data "$1" \
    -w '\nHTTP %{http_code}\n' "https://forge.bluejungle.net$P"
else
  curl -sS -K "$C" -X "$M" -H 'Accept: application/json' -w '\nHTTP %{http_code}\n' "https://forge.bluejungle.net$P"
fi
