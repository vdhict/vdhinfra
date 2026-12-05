# inc-2026-12-05-001 — read-only diagnosis (k8s-engineer), measured 2026-12-05T04:31Z–04:40Z

No restarts, no writes, no second TCP connection to the coordinator Zigbee port (6638).
Only the SLZB HTTP status endpoints were read.

## Z2M pod
- pod zigbee2mqtt-7c4958d49d-8p85m, node vdhclu01node01, created 2026-11-23T08:12:10Z
- image ghcr.io/koenkk/zigbee2mqtt:2.14.3@sha256:fb4a6b0f... (matches origin/main, commit e6bf5d02)
- restarts=3; last restart 2026-11-24T02:21:33Z, exit 2, cause in previous log:
  `zh:adapter:transport: TCP socket error: Error: read ETIMEDOUT` -> `Adapter disconnected, stopping`.
  The socket-error path works: Z2M exits and the kubelet restarts it. Current container started 2026-11-24T02:23:06Z.
- HelmRelease Ready=True (v26).

## Z2M log (current container, buffer starts 2026-11-24T21:28Z, 3121 lines)
- Device messages (`MQTT publish: topic 'zigbee2mqtt/0x...'`): about 200 per 10 min until the last real one at
  **2026-11-24T22:34:27Z** (23:34 local). This is about 54 min later than the ~21:40Z in the incident.
  The Z2M log shows normal traffic from 21:28Z to 22:34Z.
- After that, only bursts of exactly 16 device lines. They line up with `bridge/state online` (HA restart ->
  retained cache republish): 26-11 11:14Z, 29-11 06:21Z, 01-12 09:11Z to 10:17Z (x7), 02-12 15:07Z to 15:41Z (x4),
  03-12 06:26Z. These are cached states, not radio traffic.
- Counts in the whole buffer: `Adapter disconnected`=0, `SRSP`=0, `Failed to ping`=0, `ECONNRESET`=0, `ETIMEDOUT`=0,
  `socket`=0, `error`=20, `warning`=145 (warnings are long MQTT payload lines, not adapter faults).
- All 20 errors are failed outgoing commands (from 2026-11-25T20:00Z on), each one:
  `SREQ: AF - dataRequest ... failed with status '(0x02: INVALID_PARAM)' (expected '(0x00: SUCCESS)')`.
  The coordinator still answers SREQs over the socket, but rejects AF data requests.
- Nightly `Wrote coordinator backup` still succeeds (02:23Z daily, last 2026-12-05).
- `bridge/health` is published every 10 min up to now, so Z2M -> MQTT works (mosquitto pod Running, 0 restarts, 172d).

## Z2M config (configuration.yaml on the PVC + env)
- serial: adapter zstack, port tcp://slzb.vdh.lan:6638, baudrate 115200
- advanced.last_seen: ISO_8601
- availability: only `active.timeout: 60` and `passive.timeout: 2000`. There is **no `enabled: true`**, so
  availability is OFF. That is why Z2M never marked any device unavailable.

## SLZB coordinator (HTTP /ha_info, /ha_sensors, /metrics; read at 2026-12-05T04:31:44Z)
- model SLZB-06P10, radio CC2674P10, Zigbee fw 20260311 (coordinator), ESP fw v3.2.8 release channel,
  Ethernet true, Wi-Fi off, ESP temp 53.3 C, Zigbee chip temp 50.0 C
- device uptime 1860416 s -> booted **2026-11-13T15:44:48Z**. No ESP reboot or power loss near 24-11 22:34Z.
- socket_uptime 958125 s -> socket up since **2026-11-24T02:22:59Z** (this is the current Z2M container's
  connection), socket clients = 1. The TCP session was never dropped at the stop time.

## Network path (UniFi, read only: integration clients filter by IP, stat/user/<mac>, stat/device/<switch mac>)
- SLZB wired MAC ..:ab:17, 172.16.3.235 fixed IP, CLIENT-VLAN, USW Flex Mini port 3, 100 Mbps full duplex
- port 3: up, rx/tx errors 0, drops 0; switch uptime 15088485 s (about 174 d), fw 2.1.6
- client assoc_time / disconnect_timestamp 2026-12-03T01:06:15Z (UDM self-update window), so nothing on 24-11.
  The socket uptime shows that this did not break the TCP session either.

## Conclusion (hypothesis, consistent with all readings)
The ESP32 side of the SLZB and the TCP socket stayed up. The Zigbee (Z-Stack) side stopped delivering
AF traffic at 22:34:27Z. AF dataRequest returning INVALID_PARAM is what Z-Stack returns when the coordinator
endpoint is not registered. That matches a CC2674 radio reset or hang behind a live socket: the endpoint
registration is lost, incoming AF frames are not forwarded and outgoing ones are refused. Z2M has no socket
error to react to, and availability is off, so it reports "connected" and shows frozen states.
Not proven: the SLZB does not expose a radio-reset counter over HTTP.

## Monitoring check (Loki)
- Z2M logs are in Loki under {namespace="home-automation", app="zigbee2mqtt"}. Device-message count over
  the last 30 min = 0 (empty vector) at 04:39Z.
