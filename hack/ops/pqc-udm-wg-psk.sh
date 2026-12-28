#!/bin/bash
# pqc-udm-wg-psk.sh: set or clear the WireGuard preshared key (the post-quantum layer) of ONE peer on the UDM's
# WireGuard server VDHVPN02 (tsk-2026-12-20-112). Runs on the Mini (UniFi API key in config/unifi-api-key).
# Never prints key material: only HTTP status, field names and the PSK length.
#   usage:  echo "<psk base64, 44 chars>" | pqc-udm-wg-psk.sh set <peer-name>
#           pqc-udm-wg-psk.sh clear <peer-name>          # rollback: removes the PSK again
# The peer MUST get the same PSK on the client side in the same step, or it can no longer connect.
set -u
umask 077
[ $# -eq 2 ] || { echo "usage: $0 status|set|clear <peer-name>"; exit 64; }
K=$(cat ~/Code/homelab-migration/config/unifi-api-key)
NET=5cd479b4-788e-4982-ada7-8b8ef6a92c2c   # VDHVPN02 (wireguard-server), measured 2026-12-20
B=https://172.16.2.1/proxy/network/v2/api/site/default/wireguard
if [ "$1" = status ]; then
  set -o pipefail
  curl -fsSk -H "X-API-KEY: $K" "$B/users" |
    jq -ecs --arg n "$2" '
      select(length == 1) | [.[0][] | select(.name == $n)] |
      select(length == 1) | .[0] |
      {name, psk_len: ((.preshared_key // "") | length), interface_ip}' 2>/dev/null
  exit $?
fi
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
curl -sk -H "X-API-KEY: $K" "$B/users" > "$T/all.json"
jq --arg n "$2" '[.[]|select(.name==$n)]' "$T/all.json" > "$T/peer.json"
[ "$(jq length "$T/peer.json")" = 1 ] || { echo "peer not unique or not found"; exit 2; }
case "$1" in
  set) read -r PSK; [ "${#PSK}" = 44 ] || { echo "psk must be 44 base64 chars"; exit 3; }
       printf '%s' "$PSK" > "$T/psk"; unset PSK
       jq --rawfile p "$T/psk" '[.[0] + {preshared_key:$p}]' "$T/peer.json" > "$T/body.json" ;;
  clear) jq -c '[.[0] | del(.preshared_key)]' "$T/peer.json" > "$T/body.json" ;;
  *) echo "status|set|clear"; exit 64 ;;
esac
code=$(curl -sk -o "$T/resp.json" -w '%{http_code}' -X PUT -H "X-API-KEY: $K" -H 'Content-Type: application/json' --data @"$T/body.json" "$B/$NET/users/batch")
echo "PUT http $code"
curl -sk -H "X-API-KEY: $K" "$B/users" | jq -c --arg n "$2" '.[]|select(.name==$n)|{name, psk_len:((.preshared_key//"")|length)}'
[ "$code" = 200 ]
