# chg-2026-11-28-002 part (a): Sonos sub Shelly, wifi link analysis (read-only)

Measured: 2026-11-28 04:22–04:24Z by udm-engineer (Hermod). No writes to the UDM, APs or device.
Sources: UDM 172.16.2.1 legacy API `stat/sta`, `stat/device`, `stat/session` (by MAC), `rest/wlanconf`
(only band/rate/roaming fields extracted), `stat/rogueap` (24 h); device read-only RPC `Shelly.GetDeviceInfo`,
`WiFi.GetStatus`, `Sys.GetStatus` (HTTP GET). `rest/dynamicdns` not called. Client found by IP 172.16.4.27 ->
MAC 34:b7:da:92:6e:64, never by name.

## 1. Device

- Model S3SW-001P8EU (Shelly 1PM Mini **Gen3**, not Gen2; Espressif, 2.4 GHz only). Firmware 2.1.1
  (build 20261026). Stable 2.2.1 is offered by the device.
- Uptime 9244 s at 04:23:28Z, so the device booted at **01:49:24Z**; `reset_reason` 3.
- Note for the security review: the device reports `auth_en: false` (local RPC needs no password).

## 2. Current link (stat/sta + device WiFi.GetStatus agree)

| Field | Value |
|---|---|
| AP | AP01 - Trapkast (84:78:48:c8:65:43, UAPA6AC, fw 8.8.14) |
| SSID / VLAN | VDHIOT / IOT-VLAN (vlan 250) |
| Radio / channel / width | ng (2.4 GHz) / 6 / HT20 |
| Signal / noise | -65 dBm (UDM) / -66 dBm (device); noise -89 dBm, so SNR about 24 dB |
| tx / rx rate | 65 Mbps / 13 Mbps |
| Retries | tx_retries 0, retry 0.0 % |
| Satisfaction / anomalies | 100 / 0 |
| Associated since | 01:49:29Z (disconnect_timestamp 01:49:23Z = the reboot) |

## 3. Roaming and disconnect history (stat/session for this MAC)

| Assoc (UTC) | AP | Duration | Ends |
|---|---|---|---|
| 2026-11-19 02:00:42 | AP05 - Meterkast (U7LR) | 776752 s | 2026-11-28 01:46:34 |
| 2026-11-28 01:47:32 | AP01 - Trapkast | 84 s | about 01:48:56 |
| 2026-11-28 01:49:29 | AP01 - Trapkast | current | open |

Reading:
- Through the whole HA-loss window (00:00–01:43Z) the controller shows **one unbroken association on AP05**.
  The 11 HA losses do not appear as wifi disassociations. Caveat: UniFi session records can merge very short
  reconnects, and `/stat/event` no longer exists on Network 10.x/11.x, so sub-minute drops cannot be ruled out.
- The firmware update gave two reassociations (01:47:32 and 01:49:29) and moved the device from AP05 to AP01.
  The jump from -72 to -66 is that **AP change**, not a radio improvement in the firmware.
- No session records exist between 2026-09-09 and 2026-11-19. That is probably history lost in the
  Mongo->Postgres move on 11.0; do not read it as an outage.

## 4. 2.4 GHz radio situation (all APs)

| AP | Channel | tx power | CU total | CU self rx/tx | 2.4 clients | min_rssi |
|---|---|---|---|---|---|---|
| AP01 Trapkast (current) | 6 | 16 | **73 %** | 20/12 | 20 | off |
| AP05 Meterkast (previous) | 6 | 17 | 55 % | 46/5 | 5 | off |
| AP06 Keuken | 6 | 17 | 60 % | 0/9 | 10 | off |
| AP03 Slaapkamer | 6 | 17 | 46 % | 36/7 | 16 | **on, -80** |
| AP04 Zolder | 6 | 17 | 41 % | 32/3 | 6 | off |
| AP02 Stube | 6 | 17 | 27 % | 22/3 | 3 | off |

- **All six APs run 2.4 GHz on channel 6, HT20, auto power.** Every AP shares one collision domain.
  On AP01, 73 % airtime is busy, but only 32 % of that is its own traffic.
- Neighbour scan (24 h, BSSIDs seen by our APs, including our own SSIDs): ch1 = 18, ch6 = 196, ch11 = 24,
  plus a few on ch3/4/7/8/9. The scan RSSI field mixes units, so only the counts are used here.
- Kick settings that can affect this client:
  - VDHIOT WLAN: `minrate_ng_enabled` true, 9000 kbps, advertising rates on, preference `manual`.
    The current rates (65/13 Mbps) are well above that.
  - Only AP03 has min_rssi set (-80). It does not apply to AP01 or AP05.
  - BSS transition is off, fast roaming is off, enhanced_iot is on, PMF is disabled, WPA2, DTIM 1.
  - Per brief, **none of these are to be relaxed**; they are reported only.

## 5. Options

Any change that drops wifi clients runs **only 01:00–06:00 local** (AGR-082). A 2.4 GHz channel change
re-associates every 2.4 GHz client on that AP. Locking a client also forces a reassociation.

### (1) Move the device or the AP
- Pros: fixes the cause if the link is marginal; no config risk.
- Cons: physical work by a person. The device sits in the Sonos sub's power path, so options are limited.
  At -65 dBm / 24 dB SNR / 0 % retries the current link is not marginal, so the gain is small now.
- Risk: low. Use only if the -72 (AP05) situation comes back.

### (2a) Lock the client to AP01 (UniFi "lock to AP")
- Pros: stops it drifting back to AP05 (-72) after the next reboot or firmware update. One reassociation.
- Cons: if AP01 goes down, the device has no fallback. Also, AP01 is the busiest 2.4 GHz radio (73 % CU,
  20 clients). Locks are easy to forget and age badly.
- Risk: low-medium. Window 01:00–06:00.

### (2b) Repeater or range extender
- Pros: none useful here; signal is already adequate.
- Cons: on 2.4 GHz a repeater roughly halves airtime and adds another BSS on an already full channel.
  It is another device to manage, and mesh uplinks on a channel-6-everywhere plan make things worse.
- Risk: medium. **Not recommended.**

### (3) Fixed 2.4 GHz channel plan (1/6/11 across the six APs)
- Pros: removes co-channel contention for every IoT device, not just this one. It is the most likely
  structural cause of intermittent IoT drops while still associated. Ch1/11 have far fewer neighbours than ch6.
  Example split, to be confirmed against AP placement in part (b): AP01=1, AP05=11, AP06=11,
  AP03=6, AP04=1, AP02=6.
- Cons: all 2.4 GHz clients on each changed AP re-associate. Some IoT devices (Sonos S1 on 2.4, older
  ESP) can be slow to rejoin. It must be done per AP with the full `radio_table` PUT, then read back via
  `stat/device`.
- Risk: medium (wifi change that drops clients). Window 01:00–06:00 only. Do one AP at a time, use a
  canary rollback to channel 6, and check after each step that the client count recovered.

## 6. Recommendation

1. **First, correlate before changing the network.** The 11 HA losses happened while UniFi shows a continuous
   association on AP05. Part (b) should line up the HA unavailable timestamps with the device's own
   behaviour (2.1.0 to 2.1.1 update window, cloud/RPC/WebSocket reconnects) and check for a non-wifi cause.
   Since 01:49Z the device is on AP01 with a clean link. Watch it for 24 h on 2.1.1 before acting.
   (Updating to 2.2.1 is a device-side decision, not mine.)
2. If losses continue with a clean link on AP01: do **option 3** (1/6/11 channel plan) in the 01:00–06:00
   window. It is the structural fix and benefits the whole IoT estate.
3. Use option 2a (lock to AP01) only as a stopgap if the device drifts back to AP05 and drops again.
   Option 1 only if signal worsens. Option 2b is not recommended.

Change-log readiness for a later write: risk medium; test plan = GET-after-PUT diff of `radio_table.channel`
per AP, plus 2.4 GHz client count back to baseline, plus HA `unavailable` count for this device = 0 over 24 h.
