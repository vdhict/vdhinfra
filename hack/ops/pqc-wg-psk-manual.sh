#!/bin/bash
# Run on the Mac with jq and independent SSH access to the Mini.
set +x
set -uo pipefail
usage() { echo "Gebruik: $0 mac|router|rollback <peer-name>" >&2; exit 64; }
[ "$#" = 2 ] || usage
mode=$1
peer=$2
case "$peer" in
  'MacBook Sander') expected=mac ;;
  VDHMOBRTR|VDHMOBROUTER) expected=router ;;
  *) usage ;;
esac
[ "$mode" = "$expected" ] || [ "$mode" = rollback ] || usage
udm=${PQC_UDM_SCRIPT:-'~/.local/bin/pqc-udm-wg-psk'}
server=192.168.4.1
mini() {
  ssh -o BatchMode=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 mini-host "$@"
}
# The allowlist excludes single quotes. SSH passes one command to the remote shell.
remote() { mini "$udm $1 '$peer'"; }
wipe() { printf '' | pbcopy || echo "Wis het klembord zelf!" >&2; }

rollback() {
  trap '' INT TERM HUP
  trap - EXIT
  local attempt result=3
  for attempt in 1 2 3; do
    if remote clear </dev/null >/dev/null 2>&1; then
      result=$1
      break
    fi
    [ "$attempt" = 3 ] || sleep 1
  done
  wipe
  echo "Verwijder de regel PresharedKey, sla op en zet de tunnel uit en weer aan." >&2
  if [ "$result" = 3 ]; then
    echo "LET OP! WISSEN MISLUKT! Voer uit: pqc-wg-psk-manual.sh rollback '$peer'" >&2
  fi
  exit "$result"
}
[ "$mode" != rollback ] || rollback 0

wait_seconds=${PQC_WAIT:-540}
poll=${PQC_POLL:-5}
[[ $wait_seconds =~ ^(0|[1-9][0-9]*)$ && $poll =~ ^(0|[1-9][0-9]*)$ ]] || usage
refuse() { echo "$1" >&2; exit 1; }
status=$(remote status </dev/null) || refuse "Kan de peerstatus niet ophalen."
ip=$(printf '%s\n' "$status" | jq -ers --arg peer "$peer" '
  select(length == 1) | .[0] | select(.name == $peer and .psk_len == 0) |
  (.interface_ip // "")') || refuse "Ongeldige status of er is al een PSK."

# Return 0 for utun, 1 for another interface, 2 for an unknown route.
tunnel_route() {
  local info
  info=$(route -n get "$server" 2>/dev/null) || return 2
  case "$info" in
    *"interface: utun"*) return 0 ;;
    *"interface: "*) return 1 ;;
    *) return 2 ;;
  esac
}
router_ping() { mini "ping -c 1 $ip" </dev/null >/dev/null 2>&1; }
if [ "$mode" = mac ]; then
  tunnel_route
  [ "$?" = 1 ] || refuse "Controleer de route en zet de tunnel eerst uit."
else
  ip=${ip%/*}
  [[ $ip =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || refuse "Ongeldig tunneladres."
  router_ping || refuse "De router antwoordt niet vanaf de Mini."
fi

unset key
key=$(openssl rand -base64 32) || refuse "Sleutel maken mislukt."
[ "${#key}" = 44 ] || refuse "Ongeldige sleutellengte."
trap 'rollback 1' EXIT
trap 'exit 1' INT TERM HUP
printf '%s\n' "$key" | remote set >/dev/null 2>&1 || refuse "PSK instellen mislukt."
printf 'PresharedKey = %s' "$key" | pbcopy || refuse "Kopiëren mislukt."
unset key
echo "Plak de regel onder [Peer] in de WireGuard-configuratie, sla op en zet de tunnel uit en weer aan."

deadline=$((SECONDS + wait_seconds))
down=no
while [ "$SECONDS" -lt "$deadline" ]; do
  if [ "$mode" = mac ]; then
    tunnel_route
    state=$?
    if [ "$state" = 0 ] && [ "$down" = yes ]; then
      ping -c 1 -W 1000 "$server" >/dev/null 2>&1 || state=2
    fi
  else
    router_ping
    state=$?
    # BSD ping returns 2 for no replies. SSH transport errors return 255.
    [ "$state" != 2 ] || state=1
  fi
  if [ "$state" = 1 ]; then
    down=yes
  elif [ "$state" = 0 ] && [ "$down" = yes ] && [ "$SECONDS" -lt "$deadline" ]; then
    trap - EXIT INT TERM HUP
    wipe
    echo "Gelukt! De tunnel antwoordt met de nieuwe PSK."
    exit 0
  fi
  remaining=$((deadline - SECONDS))
  [ "$remaining" -gt 0 ] || break
  [ "$poll" -le "$remaining" ] || poll=$remaining
  sleep "$poll" || exit 1
done
echo "Time-out bij het testen van de tunnel." >&2
exit 1
