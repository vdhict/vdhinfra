# inc-2026-12-05-001 — follow-up branch: alert + availability (k8s-engineer), 2026-12-05

Branch `fix/inc-2026-12-05-001-z2m-alert` from origin/main e2b60f76. Not pushed: the coordinator pushes.

## 1. Loki rule Zigbee2MQTTNoDeviceMessages (loki-rules.yaml, new key zigbee2mqtt.yaml)
- expr: (sum(count_over_time({namespace="home-automation", app="zigbee2mqtt"} |~ `topic .zigbee2mqtt/0x[0-9a-f]+.` [20m])) or vector(0)) < 20, for 5m, severity warning, component zigbee2mqtt
- baseline (Loki query_range 2026-11-19T17:20Z to 2026-11-24T22:30Z, step 20m, 294 points): min 138, p1 272, median 430
- backtest of the exact expr (Loki instant query): 2026-11-24T22:50Z not firing, 23:00Z = 0 (firing), 2026-12-05T04:30Z = 0 (firing),
  04:45Z after the fix = not firing. Alert after `for` is at most ~31 min after the last message.
- caveat: two HA restarts within 20 min give 32 cached-state lines and can mask the alert for that window.
- YAML: yq parses all 5 rule files; the ConfigMap is mounted whole on /etc/loki/rules/fake, so the new key needs no mount change.

## 2. Alertmanager route (alertmanager-secret.yaml)
- The forge-monitoring route matcher went from `component = forge-monitoring` to `component =~ "forge-monitoring|zigbee2mqtt"`, in 3 places.
  This is the existing pka-team route: p3 at 07–23, p1 (silent) at 23–07, never HA, never the owner topic, never a card.
- `amtool check-config` (in the alertmanager pod, config on stdin): SUCCESS, 8 receivers.
- `amtool config routes test`: component=zigbee2mqtt severity=warning -> ntfy-team-day,ntfy-team-night (the time interval picks one).
  component=forge-monitoring -> same as before. severity=warning without component -> cards (unchanged).

## 3. ZIGBEE2MQTT_CONFIG_AVAILABILITY_ENABLED: true (zigbee2mqtt helmrelease)
Existing timeouts stay: active (routers/plugs) 60 min, passive (battery end devices: FP300, door, soil) 2000 min (~33 h).
HA impact. Read only: 205 Z2M entities (template API, device identifiers contain zigbee2mqtt) matched against
66 automations in automations.yaml; package automations are covered too (6 files, none reference Z2M entities).
11 automations reference a Z2M entity. What changes when one goes `unavailable`:
- Woonlaag - Nachtelijke uit (1753005600008), Woonkamer Dawn Backstop (woonkamer_dawn_backstop),
  Woonkamer Avond - Uit bij afwezigheid (woonkamer_avond_uit). Their all-clear trigger/condition requires
  is_state(FP300 woonkamer presence,'off'). With the sensor unavailable they no longer switch the living-room
  lights off on absence, so lights stay on. This fails safe (the opposite of the frozen "off" in this incident).
  It only applies after 33 h of FP300 silence.
- Trapkast licht (1743594938098): the state triggers `to: on` / `to: off` on the door contact also fire on
  recovery (unavailable -> on/off), so the lamp may switch on, or off after 15 s, once when the sensor returns.
- Energiepiek 03-12 (energiepiek_20261203_tuin, one-off, date has passed) and Extreme Price Mode (extreme_price_mode):
  plug ...0720 `to: on` fires on recovery (unavailable -> on). Price mode stores and restores switch states,
  and a plug that is unavailable at that moment can be stored as unavailable.
- No change: Adaptieve Verlichting Begane Grond and the woonkamer_avond_uit fallback (has_value + age check on FP300 lux,
  FP2 fallback), Irrigatie Achtertuin (rejects unknown/unavailable), Kerstverlichting, Fontein Uitzetten,
  Tuin Fontein Aan bij Muziek (time/media triggers, they only command the plugs).
