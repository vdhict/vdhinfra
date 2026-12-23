"""Stand versie 2: apparaten, zon, weer per uur, stroom en verjaardagen, plus de robot.

Alles is optioneel: ontbreekt een bron of is hij onleesbaar, dan blijft dat veld weg. Nooit gokken."""
import asyncio
from datetime import timedelta
import re

from . import STAND, bron, eis, getal, lokaal, staat

# Zolang geldt "klaar" na de laatste was (de stekker weet niet of de trommel al leeg is).
KLAAR = timedelta(hours=3)
# Lengte van het goedkoopste blok stroom.
BLOK = timedelta(hours=3)
WITGOED = {"loopt": "input_boolean", "plan": "input_text", "start": "input_datetime",
           "klaar": "input_datetime", "eind": "sensor"}
VORM = {"witgoed": None, "vaatwasser": {"status": "sensor", "eind": "sensor"},
        "robot": {"stofzuiger": "vacuum", "na_maaltijd": "button"}}
LOS = {"zon": "sun", "stroom": "sensor", "verjaardagen": "calendar", "weer_uren": "weather"}
SLEUTELS = {*VORM, *LOS}


def controleer(c):
    def bronnen(x, vorm):
        eis(isinstance(x, dict) and x.keys() == vorm.keys())
        for veld, naam in x.items():
            eis(re.fullmatch(vorm[veld] + r"\.[a-z0-9_]+", naam))

    for veld, domein in LOS.items():
        if veld in c:
            eis(re.fullmatch(domein + r"\.[a-z0-9_]+", c[veld]))
    for veld in ("vaatwasser", "robot"):
        if veld in c:
            bronnen(c[veld], VORM[veld])
    if "witgoed" in c:
        eis(isinstance(c["witgoed"], dict) and c["witgoed"].keys() <= {"wasmachine", "droger"})
        for x in c["witgoed"].values():
            bronnen(x, WITGOED)


def moment(s):
    """Tijd uit een input_datetime of een tijdsensor; anders None."""
    if not s:
        return None
    try:
        return lokaal(s.state)
    except (ValueError, TypeError):
        return None


def vorm(stand, klaar_om=None):
    return dict(stand=stand, klaar_om=klaar_om.isoformat() if klaar_om else None)


def witgoed(hass, b, nu):
    s = {veld: staat(hass, naam) for veld, naam in b.items()}
    loopt = s["loopt"]
    if not loopt or loopt.state not in ("on", "off"):
        return None
    if loopt.state == "on":
        eind = moment(s["eind"])
        return vorm("bezig", eind if eind and eind > nu else None)
    plan = s["plan"].state.split("|") if s["plan"] else []
    start = moment(s["start"])
    if plan and plan[0] == "gepland" and start and start > nu:
        duur = getal(plan[5], 1, 600) if len(plan) > 5 else None
        return vorm("gepland", start + timedelta(minutes=duur) if duur else None)
    klaar = moment(s["klaar"])
    return vorm("klaar" if klaar and timedelta(0) <= nu - klaar < KLAAR else "uit")


def vaatwasser(hass, b, nu):
    s = staat(hass, b["status"])
    stand = s and {"inactive": "uit", "ready": "uit", "delayedstart": "gepland", "run": "bezig", "pause": "bezig",
                   "finished": "klaar"}.get(s.state)
    if not stand:
        return None
    eind = moment(staat(hass, b["eind"]))
    return vorm(stand, eind if stand in ("bezig", "gepland") and eind and eind > nu else None)


def robot(hass, b):
    s = staat(hass, b["stofzuiger"])
    stand = s and {"docked": "dok", "cleaning": "bezig", "returning": "bezig", "paused": "bezig",
                   "error": "fout"}.get(s.state)
    return stand and dict(stand=stand)


def apparaten(hass, c, nu):
    # Elk apparaat los: een kapotte bron haalt de andere niet mee weg.
    uit = {naam: veilig(lambda: witgoed(hass, b, nu)) for naam, b in c.get("witgoed", {}).items()}
    if "vaatwasser" in c:
        uit["vaatwasser"] = veilig(lambda: vaatwasser(hass, c["vaatwasser"], nu))
    if "robot" in c:
        uit["robot"] = veilig(lambda: robot(hass, c["robot"]))
    return {k: v for k, v in uit.items() if v}


def zon(hass, naam, nu):
    """Op en onder van vandaag. sun.sun geeft de eerstvolgende keer; die van morgen is op een minuut na vandaag."""
    s = hass.states.get(naam)
    if not s:
        return None
    uit = {}
    for veld, bronveld in (("op", "next_rising"), ("onder", "next_setting")):
        t = lokaal(s.attributes[bronveld])
        if t.date() > nu.date():
            t -= timedelta(days=1)
        eis(t.date() == nu.date())
        uit[veld] = t.replace(microsecond=0).isoformat()
    return uit


def stroom(hass, naam, nu):
    """Prijs nu in cent per kWh, en het goedkoopste aaneengesloten blok uit de bekende kwartierprijzen."""
    s = staat(hass, naam)
    prijs = s and getal(s.state, -5, 5)
    if prijs is None:
        return None
    uit = dict(nu=round(prijs * 100, 1))
    try:
        rijen = sorted((lokaal(r["start_date"]), lokaal(r["end_date"]), r["price_tax_included"]["amount"])
                       for r in s.attributes["forecast"])
        rijen = [r for r in rijen if r[1] > nu and r[0] < nu + timedelta(hours=24)]
        beste = None
        for i, (van, _, _) in enumerate(rijen):
            tot, som, gewicht = van, 0, timedelta(0)
            for a, b, bedrag in rijen[i:]:
                if a != tot or gewicht >= BLOK:
                    break
                tot, gewicht, som = b, gewicht + (b - a), som + bedrag * (b - a).total_seconds()
            if gewicht == BLOK and (beste is None or som < beste[0]):
                beste = (som, van, tot)
        if beste:
            uit.update(goedkoop_van=beste[1].isoformat(), goedkoop_tot=beste[2].isoformat())
    except (KeyError, TypeError, ValueError):
        pass
    return uit


async def uren(hass, naam, nu):
    eis(staat(hass, naam))
    antwoord = await hass.services.async_call("weather", "get_forecasts", dict(entity_id=naam, type="hourly"),
                                              blocking=True, return_response=True)
    uit = []
    for r in antwoord[naam]["forecast"]:
        t = lokaal(r["datetime"])
        temp, soort = getal(r.get("temperature"), -90, 60), r.get("condition")
        if t > nu - timedelta(hours=1) and temp is not None and soort in STAND:
            uit.append(dict(tijd=t.isoformat(), temp=temp, soort=soort,
                            regenkans=getal(r.get("precipitation_probability"), 0)))
    return uit[:12]


async def bewaard(cache, sleutel, nu, maak):
    """Hoogstens eens per minuut opvragen en nooit langer dan 4 s; bij een fout blijft het veld weg."""
    if cache is not None and sleutel in cache and timedelta(0) <= nu - cache[sleutel][0] < timedelta(seconds=60):
        return cache[sleutel][1]
    try:
        uit = await asyncio.wait_for(maak(), 4)
    except Exception:
        return None
    if cache is not None and uit is not None:
        cache[sleutel] = (nu, uit)
    return uit


def veilig(doe):
    try:
        return doe()
    except Exception:
        return None


async def vul(hass, c, uit, nu, cache=None):
    """Zet de velden van versie 2 bij in de stand `uit`."""
    for veld, waarde in (("apparaten", veilig(lambda: apparaten(hass, c, nu))),
                         ("zon", veilig(lambda: zon(hass, c["zon"], nu))),
                         ("stroom", veilig(lambda: stroom(hass, c["stroom"], nu)))):
        if waarde:
            uit[veld] = waarde
    if uit.get("weer") and c.get("weer"):
        weer = dict(uit["weer"])
        nu_weer = staat(hass, c["weer"])
        if nu_weer and nu_weer.state in STAND:
            weer["soort"] = nu_weer.state
        naam = c.get("weer_uren", c["weer"])
        lijst = await bewaard(cache, ("uren", naam), nu, lambda: uren(hass, naam, nu))
        if lijst:
            weer["uren"] = lijst
        uit["weer"] = weer
    # Valt de gewone agenda uit, dan ook geen verjaardagen: een half lijstje leest als een lege dag.
    if c.get("verjaardagen") and not (c.get("agendas") and uit.get("afspraken") is None):
        namen = [c["verjaardagen"]]
        dagen = await bewaard(cache, ("verjaardagen", nu.date()), nu, lambda: bron(hass, "agendas", namen, nu))
        if dagen:
            anders = [a for a in uit.get("afspraken") or []
                      if not any((a["titel"], a["datum"]) == (v["titel"], v["datum"]) for v in dagen)]
            uit["afspraken"] = sorted(anders + [dict(v, soort="verjaardag") for v in dagen],
                                      key=lambda r: (r["datum"], r.get("begin") or "", r["titel"]))[:200]
    return uit


async def doe(hass, c, x, nu):
    """De robot: alleen "na de maaltijd" en terug naar het dok, nooit 's nachts."""
    if x.keys() != {"soort", "id", "actie"} or x["id"] != "robot" or x["actie"] not in ("na_maaltijd", "dok"):
        return 400
    b = c.get("robot")
    if not b:
        return 404
    if not 7 <= nu.hour < 23:
        return 409
    s = hass.states.get(b["stofzuiger"])
    if not s or s.state in ("unavailable", "unknown"):
        return 502
    if x["actie"] == "dok":
        await hass.services.async_call("vacuum", "return_to_base", dict(entity_id=b["stofzuiger"]), blocking=True)
    else:
        knop = hass.states.get(b["na_maaltijd"])
        if not knop or knop.state == "unavailable":
            return 502
        await hass.services.async_call("button", "press", dict(entity_id=b["na_maaltijd"]), blocking=True)
    return 204
