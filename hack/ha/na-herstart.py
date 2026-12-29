#!/usr/bin/env python3
"""Vaste controle na elke herstart van Home Assistant: wat minstens terug moet zijn. Alleen lezen.

Gebruik op de beheermachine: python3 hack/ha/na-herstart.py [--wacht 900]
De lijst groeit mee: zet erbij wat bij een herstart gemist bleek.
Exit 0 als alles er is, anders 1 met de ontbrekende entiteiten. De OpenTherm Gateway herstelt zichzelf
(packages/herstart_herstel.yaml: drie keer herladen en dan hoogstens een extra herstart), dus wacht daarvoor 15 minuten.
"""
import argparse, json, os, sys, time, urllib.request

HA = os.environ.get("HA_URL", "http://172.16.2.237:8123")
MINIMUM = {
    "verwarming": ["climate.woonkamer", "climate.woonkamer_opentherm_thermostaat",
                   "binary_sensor.woonkamer_opentherm_thermostaat_centrale_verwarming_1", "climate.badkamer"],
    "energie en auto": ["sensor.auto_accu", "sensor.auto_gezien", "binary_sensor.evcc_garage_connected"],
    "koelkast": ["switch.energy_socket_switch_lock_17"],
    "licht en geluid": ["light.voordeur", "media_player.keuken", "media_player.woonkamer"],
    "bord en agenda": ["calendar.familie", "weather.forecast_thuis"],
}


def standen(token):
    r = urllib.request.Request(HA + "/api/states", headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(r, timeout=30) as a:
        return {s["entity_id"]: s["state"] for s in json.load(a)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--wacht", type=int, default=0, help="seconden blijven proberen")
    a = p.parse_args()
    with open(os.path.expanduser("~/.config/pka-ha/token")) as f:
        token = f.read().strip()
    eind = time.time() + a.wacht
    while True:
        try:
            s = standen(token)
            mist = {g: [e for e in l if s.get(e, "unavailable") == "unavailable"] for g, l in MINIMUM.items()}
        except Exception as fout:
            s, mist = {}, {"home assistant": [type(fout).__name__]}
        mist = {g: l for g, l in mist.items() if l}
        if not mist or time.time() >= eind:
            break
        time.sleep(30)
    print("onbereikbaar in totaal:", sum(v == "unavailable" for v in s.values()))
    for g, l in mist.items():
        print("MIST", g, ", ".join(l))
    print("na-herstart:", "NIET GEHAALD" if mist else "gehaald (%d entiteiten)" % sum(map(len, MINIMUM.values())))
    sys.exit(1 if mist else 0)


main()
