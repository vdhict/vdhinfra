# inc-2026-12-05-001 — fix: Z2M pod restart (k8s-engineer), measured 2026-12-05T04:34Z–04:39Z

## 1. Snapshot first
- ReplicationSource home-automation/zigbee2mqtt, spec.trigger.manual=inc-2026-12-05-001-043415
- result: lastManualSync=inc-2026-12-05-001-043415, lastSyncTime=2026-12-05T04:34:28Z, duration 13.2 s, Successful

## 2. Action
- 04:34:32Z `kubectl -n home-automation rollout restart deploy/zigbee2mqtt`; rollout done 04:35:35Z
- new pod zigbee2mqtt-c47f8987f-p242v, 0 restarts

## 3. Pass checks (all green, so no Zigbee-chip restart and no SLZB reboot)
- startup: 04:35:18Z `Socket opened`, 04:35:26Z `zigbee-herdsman started (resumed)`, coordinator fw revision 20260310,
  `Currently 20 devices are joined`, 04:35:26Z `Zigbee2MQTT started!`. Counts: `Adapter disconnected`=0,
  `error`=0, `SRSP`=0, `INVALID_PARAM`=0.
- live device traffic in the pod log after 04:35:30Z: 30/20/12/6 messages per minute (04:35–04:38),
  6 distinct devices within 3 min (two power meters at 22 and 24 messages, with changing power values).
- Loki: sum(count_over_time({namespace="home-automation",app="zigbee2mqtt"} |~ "topic .zigbee2mqtt/0x" [10m])) = 70 at 04:38:31Z (needed >20).
- FP300: 3 sensors joined. Live reports at 04:35:57Z and 04:36:10Z (presence true), and 04:37:35Z (presence **false**).
  So presence is changing again. Illuminance was 0 (night).
- commands: the two devices that timed out (the 7 and 13 failed AF dataRequests in the old log) are an OSRAM and
  an Innr plug. A read-only `zigbee2mqtt/<dev>/get {"state":""}` (genOnOff attribute read, no switching) was sent
  at 04:38:46Z. Answers came at 04:38:47Z (state ON, lqi 43) and 04:38:48Z (state OFF, lqi 27). Z2M log
  errors in that window: 0.

## Rollback
Not needed. The restart changes no state: same image, same config and pairing (zigbee-herdsman "resumed").
