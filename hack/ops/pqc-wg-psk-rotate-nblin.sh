#!/bin/bash
# pqc-wg-psk-rotate-nblin.sh: rotate the WireGuard PSK of the laptop peer "vdhnblin01" (UDM VDHVPN02) in one step on
# BOTH sides, with a handshake test and automatic rollback (tsk-2026-12-20-112). Run on vdhnblin01 while at home
# (LAN) so a failure cannot lock out the laptop. Needs: nmcli, openssl, ssh mini-host, the NetworkManager connection
# "vdhvpn02". Prints no key material. The old PSK is kept in a 0600 temp file only until the test passes.
set -u
umask 077
CONN=vdhvpn02; PEER=vdhnblin01; SRV_TUN=192.168.4.1
UDMS=${PQC_UDM_SCRIPT:-'~/.local/bin/pqc-udm-wg-psk'}   # path on the Mini
W=$(mktemp -d); trap 'shred -u "$W"/* 2>/dev/null; rm -rf "$W"' EXIT
# Guard: only on the home LAN (route to the UDM not through a tunnel, Mini answers), so a failed rotation cannot strand the laptop.
DEV=$(ip -4 route get 172.16.2.201 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)
case "$DEV" in ""|vdhvpn02|tailscale0|wg*) echo "not on the home LAN (dev=${DEV:-none}), skipping"; exit 0 ;; esac
ping -c 1 -W 2 172.16.2.201 >/dev/null 2>&1 || { echo "Mini does not answer, skipping"; exit 0; }
PRIV=$(nmcli -s -g wireguard.private-key connection show $CONN) || exit 2
PEERLINE=$(nmcli -s -g wireguard.peers connection show $CONN | head -1)   # "<pub> preshared-key=.. allowed-ips=.. endpoint=.."
SRV=${PEERLINE%% *}; ENDP=$(echo "$PEERLINE" | sed -n 's/.*endpoint=\([^ ]*\).*/\1/p' | tr -d '\\')
OLD=$(echo "$PEERLINE" | sed -n 's/.*preshared-key=\([^ ]*\).*/\1/p')
ALLOWED=$(echo "$PEERLINE" | sed -n 's/.*allowed-ips=\([^ ]*\).*/\1/p' | tr ';' ',')
ADDR=$(nmcli -g ipv4.addresses connection show $CONN)
[ -n "$SRV" ] && [ -n "$ENDP" ] && [ -n "$ADDR" ] || { echo "could not read the connection"; exit 2; }
mkconf() { # $1 = psk
  { echo "[Interface]"; echo "PrivateKey = $PRIV"; echo "Address = $ADDR"; echo "DNS = 172.16.2.1, ~bluejungle.net"
    echo; echo "[Peer]"; echo "PublicKey = $SRV"; [ -n "$1" ] && echo "PresharedKey = $1"
    echo "AllowedIPs = $ALLOWED"; echo "Endpoint = $ENDP"; echo "PersistentKeepalive = 25"; } > "$W/$CONN.conf"
}
swap() { # $1 = psk ; replaces the NetworkManager connection
  nmcli connection down $CONN >/dev/null 2>&1; nmcli connection delete $CONN >/dev/null 2>&1
  mkconf "$1"; nmcli connection import type wireguard file "$W/$CONN.conf" >/dev/null || return 1
  nmcli connection down $CONN >/dev/null 2>&1
  nmcli connection modify $CONN connection.autoconnect no ipv4.ignore-auto-dns yes ipv6.method disabled || return 1
}
test_tunnel() { nmcli connection up $CONN >/dev/null 2>&1 || return 1; sleep 4; ping -c 3 -W 2 -I $CONN $SRV_TUN >/dev/null 2>&1; r=$?; nmcli connection down $CONN >/dev/null 2>&1; return $r; }
NEW=$(openssl rand -base64 32)
echo "$NEW" | ssh mini-host "$UDMS set $PEER" >/dev/null || { echo "UDM side failed, nothing changed"; exit 1; }
sleep 5
if swap "$NEW" && test_tunnel; then echo "rotated: handshake OK with the new PSK"; exit 0; fi
echo "rotation failed, rolling back"
if [ -n "$OLD" ]; then echo "$OLD" | ssh mini-host "$UDMS set $PEER" >/dev/null
else ssh mini-host "$UDMS clear $PEER" >/dev/null; fi
sleep 5; swap "$OLD"; test_tunnel && echo "rolled back, tunnel OK" || echo "ROLLBACK DID NOT RESTORE THE TUNNEL"
exit 1
