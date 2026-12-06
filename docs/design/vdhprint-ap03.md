# VDHPRINT on AP03 instead of AP04 (printer-only Wi-Fi move)

- Status: **done**, 2026-11-13 11:24Z. Change: **chg-2026-10-30-004** item 5, task tsk-2026-10-30-010. Author: Hermod (`udm-engineer`).
- Evidence: `ops/evidence/chg-2026-10-30-004/wifi-move/40-*` to `43-*`.

## Why

The SSID VDHPRINT (PRINTER-VLAN 70, one client: the Snapmaker U1) carried `iot_channel_lock` on AP04, the AP04 that has to
move its 2.4 GHz radio to channel 11 (chg-2026-11-02-003). Each AP04 lock or channel experiment re-provisioned VDHPRINT. The printer
then fell back to its other saved SSID (VDHFEMFLEX, client VLAN) and needed a `kick-sta`. Team decision AGR-120 (09-11) was
to keep VDHPRINT on another AP, so that AP04 work no longer touches the printer.

## Choice of AP

AP03 (Slaapkamer, U7PG2 6.8.2) is the only other AP where the printer has a measured signal: -55 dBm on 08-11, against
-52 to -57 dBm on AP04. AP03 already carries VDHIOT, which has `iot_channel_lock` on all APs, so adding VDHPRINT puts no
new channel constraint on AP03. Measured after the move: -59/-60 dBm, satisfaction 99, ch 6, HT20.

## Why this needs no night window

AP syslog in Loki showed that on these APs each VAP runs its own hostapd. Adding a VAP (30-10, AP04) created only the new
interface. Removing one (09-11, AP04, controller 11.0.99) disabled only that interface. Both used "fast apply, full=0", and no
other station was disassociated. Make-before-break keeps the printer's own drop to a roam:

1. Create AP group `AP03-printer` (no provisioning).
2. Set VDHPRINT `ap_group_ids` to `[AP04-printer, AP03-printer]`. Only AP03 gains a VAP, and the printer stays on AP04.
3. Set VDHPRINT `ap_group_ids` to `[AP03-printer]`. AP04 drops its VAP, and the printer roams to the VDHPRINT VAP already up on AP03.

The write is a one-field `PUT rest/wlanconf/<id>` (merge), so the passphrase never passes through the tooling. The other
fields' hash was equal before and after.

## Result (measured)

- 20 non-printer clients on AP03 and AP04 had 0 re-associations from the writes. A 100 s control window before the writes also
  showed 0. In step 2 one client made a self-initiated 802.11r roam AP04 to AP06 (shown in the log). It had joined AP04 101 s earlier.
- No AP reboot or radio restart. AP uptimes stayed monotonic, and only the targeted AP's cfgversion changed in each step. AP04
  also took a no-op fast apply in step 2.
- The printer left AP04 and associated on AP03 in the same second (11:24:17Z). It did not fall back to VDHFEMFLEX, and no kick-sta was needed.
- From vdhmini01: `nc -z` 172.16.7.10 7125 and 80 open, control NAS 5001 open, negative 7999 closed. Moonraker
  klippy `ready`, Fluidd 200.

## Still open

- AP04 2.4 GHz is still pinned by VDHIOT's `iot_channel_lock` (VDHIOT runs on all APs and has 0 clients on AP04). Channel 11 on
  AP04 needs VDHIOT off AP04 (the existing group `VDHIOT-zonder-AP04`) as its own change. That step no longer affects the printer.
- The group `AP04-printer` is kept as the rollback anchor and is no longer used by any WLAN.

## Rollback

Run `PUT rest/wlanconf/<VDHPRINT id>` with `{"ap_group_ids":["<AP04-printer id>"]}`, then `GET`. If the printer shows up on VDHFEMFLEX
(look it up by MAC), use `kick-sta`. Then `DELETE v2 apgroups/<AP03-printer id>`. Look the ids up by name, because they changed in 11.0.99.
