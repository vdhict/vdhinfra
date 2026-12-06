#!/usr/bin/env bash
# vdhvpn02-daily-read.sh — READ-ONLY daily check of UDM WireGuard server VDHVPN02 (wgsrv3).
# Origin: chg-2026-10-20-013 (udm-engineer). Prints ONE line, always exits 0.
#   ts | wgsrv3 present yes/no/unknown (Loki UDM syslog: last create/link-up vs Deleting/No such device)
#   | "Allow WireGuard VPNs" hits + last_hit | per peer (first word of name only) last handshake (Loki CEF)
#   | FIRST HANDSHAKE when rule last_hit or a handshake is newer than the restore at 2026-10-20T15:43Z.
# No writes, no public IPs, no keys: only GETs, and only counters/timestamps/names are printed.
# Needs: kubectl (Loki port-forward), jq, curl, the UniFi integration key file.
set -u
trap 'exit 0' EXIT

ANCHOR_ISO="2026-10-20T15:43:00Z"
ANCHOR=1792510980                      # epoch of ANCHOR_ISO
KEYFILE="${UNIFI_KEY_FILE:-$HOME/Code/homelab-migration/config/unifi-api-key}"
UDM="https://172.16.2.1/proxy/network"
NET_ID="6806794129d77163da678fc4"      # VDHVPN02
PORT="${LOKI_PF_PORT:-31077}"
NOW=$(date -u +%s)
TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
iso() { [ -n "${1:-}" ] && [ "$1" != "null" ] && date -u -r "$1" +%Y-%m-%dT%H:%MZ 2>/dev/null || echo none; }

K=$(cat "$KEYFILE" 2>/dev/null) || K=""
api() { curl -sk --max-time 15 -H "X-API-KEY: $K" "$UDM/$1"; }

# --- firewall rule counter
RULE=$(api v2/api/site/default/firewall-policies \
  | jq -r '[.[]?|select(.name=="Allow WireGuard VPNs")][0] | "\(.hits // 0) \((.last_hit // 0)/1000|floor)"' 2>/dev/null)
HITS=${RULE%% *}; LH=${RULE##* }; [ -z "$HITS" ] && HITS="err" && LH=0
LH_ISO=$( [ "${LH:-0}" -gt 0 ] 2>/dev/null && iso "$LH" || echo none )

# --- peers (names only; first word, so no personal names leak into logs)
PEERS=$(api "v2/api/site/default/wireguard/$NET_ID/users?networkId=$NET_ID" | jq -r '.[]?.name | split(" ")[0]' 2>/dev/null)

# --- Loki
kubectl -n observability port-forward svc/loki "$PORT:3100" >/dev/null 2>&1 & PF=$!; disown "$PF" 2>/dev/null
for _ in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null "http://127.0.0.1:$PORT/ready" && break; sleep 1; done
L="http://127.0.0.1:$PORT/loki/api/v1/query_range"
lq() { curl -sG --max-time 30 "$L" --data-urlencode "query=$1" --data-urlencode "start=$2000000000" \
        --data-urlencode "end=${NOW}000000000" --data-urlencode limit=500 --data-urlencode direction=backward; }

LIFE=$(lq '{hostname="VDHNGFW"} |~ "wgsrv3: (Link UP|Link DOWN|Gained carrier|Lost carrier)|(Creating|Deleting|Disabling) wgsrv3|wgsrv3. Error: No such device"' $((NOW-86400)) \
  | jq -r '[.data.result[]?.values[]? | {t:(.[0][0:10]|tonumber), m:.[1]}] | sort_by(.t) | last // empty
           | "\(.t) " + (if (.m|test("Link UP|Gained carrier|Creating")) then "up" else "down" end)' 2>/dev/null)
if [ -n "$LIFE" ]; then
  [ "${LIFE##* }" = up ] && WG="yes(last $(iso "${LIFE%% *}") up)" || WG="no(last $(iso "${LIFE%% *}") down)"
else
  WG="yes-assumed(no lifecycle line 24h; last known up at restore ${ANCHOR_ISO})"
fi

HS=$(lq '{hostname="VDHNGFW"} |= "UNIFIvpnName=VDHVPN02" |= "VPN Client Connected"' $((NOW-7*86400)) \
  | jq -r '[.data.result[]?.values[]? | {t:(.[0][0:10]|tonumber), u:(.[1]|capture("suser=(?<u>[^ ]+)").u // "?")}]
           | group_by(.u) | map("\(.[0].u) \(map(.t)|max)") | .[]' 2>/dev/null)
kill "$PF" >/dev/null 2>&1

FIRST=""
[ "${LH:-0}" -gt "$ANCHOR" ] 2>/dev/null && FIRST=" FIRST HANDSHAKE"
PEERSTR=""
for p in $PEERS; do
  t=$(printf '%s\n' "$HS" | awk -v p="$p" '$1==p{print $2}' | sort -n | tail -1)
  [ -n "$t" ] && [ "$t" -gt "$ANCHOR" ] && FIRST=" FIRST HANDSHAKE"
  PEERSTR="$PEERSTR $p=$( [ -n "$t" ] && iso "$t" || echo none-7d )"
done

echo "${TS} vdhvpn02 wgsrv3=${WG} rule51820 hits=${HITS} last_hit=${LH_ISO} peers:${PEERSTR:- none}${FIRST}"
