# Runbook: post-quantum VPN (tsk-2026-12-20-112, parent tsk-2026-12-03-977)

Owner: platform (Heph). Measured 2026-12-20 unless a line says otherwise. Repo files: `hack/ops/pqc-udm-wg-psk.sh`,
`hack/ops/pqc-wg-psk-rotate-nblin.sh`, `hack/ops/systemd/pqc-wg-psk-rotate.{service,timer}`.

## What protects what

| Path | Mechanism | Post-quantum? |
|---|---|---|
| Tailnet (headscale 0.29.8), two peers both on Tailscale 1.106 or newer | hybrid X25519 plus ML-KEM-768 WireGuard handshake, on by default | yes, per pair |
| Tailnet pair where one peer is older | plain WireGuard (Curve25519) | no, falls back without breaking |
| Tailnet control channel (ts2021, client to headscale) | Noise X25519 | no (Tailscale says it is working on it) |
| UDM WireGuard server VDHVPN02, peer with a PSK | WireGuard plus a 256-bit preshared key mixed into the handshake | yes (symmetric layer), as long as the PSK never travelled over a classical channel |
| UDM WireGuard peer without a PSK | Curve25519 only | no |

Tailscale has no PSK option and cannot be told to refuse non-PQ pairs; Rosenpass has no iOS, Android, OpenWrt or UniFi
build (Pax, 2026-12-20), so it is not used. UniFi has no native PQ VPN.

## Check commands

- On Tailscale 1.106.7, `tailscale status --json` showed no `Protocol` field. The probe measures the increase in
  `wireguard_handshake_hybrid_{initiator,responder}_completed` and `wireguard_handshake_{initiator,responder}_completed`
  from `tailscale debug metrics`. These counters cover the whole daemon and cannot identify the peer.
- Versions: cluster pods `kubectl -n network get deploy headscale-canary headscale-gezin-router -o wide` (image tag),
  Mini `tailscale version` (client) and the first line of `tailscale status` warnings (daemon), headscale
  `kubectl -n network exec deploy/headscale -- headscale version`.
- UDM peers and PSK presence (length only, never the value):
  `curl -sk -H "X-API-KEY: $(cat ~/Code/homelab-migration/config/unifi-api-key)" https://172.16.2.1/proxy/network/v2/api/site/default/wireguard/users | jq -c '.[] | {name, psk_len: ((.preshared_key//"")|length)}'`

## Set or rotate a PSK on a UDM peer (UDM API: the internal v2 endpoint, UniFi Network 10.6)

The peer and the UDM must change in the same step or the peer cannot connect. Never set the PSK on a peer whose
client you cannot edit in the same session.

1. Generate the PSK on a trusted machine into a 0600 file: `openssl rand -base64 32 > psk.key`.
2. UDM side, on the Mini: `ssh mini-host '~/.local/bin/pqc-udm-wg-psk set <peer-name>' < psk.key` (reads the PSK from
   stdin; prints only the HTTP status and the length).
3. Client side: add `PresharedKey = <psk>` to the `[Peer]` section of the client's WireGuard config (WireGuard app:
   edit the tunnel; the UniFi QR code does not carry the PSK; NetworkManager: re-import the config).
4. Test: handshake and a ping to the tunnel address 192.168.4.1. Without the PSK the same test fails (measured).
5. Rollback: `ssh mini-host '~/.local/bin/pqc-udm-wg-psk clear <peer-name>'` and remove the line on the client.

The laptop peer `vdhnblin01` does steps 1 to 5 itself every month through `pqc-wg-psk-rotate-nblin.sh` (systemd user
timer, home LAN only, automatic rollback).

### Peers without a PSK

Install the updated Mini helper with `status` support first. On a Mac with `jq` and independent SSH access to
`mini-host`, run `hack/ops/pqc-wg-psk-manual.sh mac 'MacBook Sander'` with the tunnel off, or
`hack/ops/pqc-wg-psk-manual.sh router VDHMOBRTR` (or `VDHMOBROUTER`) with the router reachable from the Mini.
The script checks that `status` reports `psk_len` 44 after `set`. Paste the clipboard line under `[Peer]` and save.

- On the Mac, keep the tunnel off for one poll (5 seconds by default), then switch it on. The script must
  observe the tunnel down, then up with a successful ping.
- On the router, apply the configuration. The Mini starts pinging after `PQC_SETTLE` seconds (default 200)
  following the change. A reply then is enough. Old session keys can work for 180 seconds
  (`REJECT_AFTER_TIME`), so keep the delay above 180 in production. Router mode requires
  `PQC_WAIT` (default 540 seconds) to exceed `PQC_SETTLE`. Both take whole seconds.

If verification fails or the test times out, the script attempts rollback. Each of up to three attempts
requires a successful `clear` and a fresh `status` reporting `psk_len` 0. Remove the line and reconnect.
Exit 3 means clearing could not be confirmed. Run the printed rollback command.

## Rollback of the cluster side

Tailscale image bumps: revert commits `3587149a` (canary) and `daf4c30a` (gezin-router) in `vdhinfra`, Flux applies
the old image. Mixed versions were measured to work (canary 1.106.6 to Mini daemon 1.104.5: pong over a direct path).
