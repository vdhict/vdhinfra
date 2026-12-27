"""Alleen de ingestelde bronnen en opdrachten voor het keukenbord."""
import asyncio
from datetime import datetime, timedelta
import hmac
from ipaddress import ip_address
import json
import logging
from math import isfinite
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Amsterdam")
LOG = logging.getLogger(__name__)
STAND = {
    "sunny": "Zonnig", "clear-night": "Helder", "partlycloudy": "Half bewolkt", "cloudy": "Bewolkt",
    "fog": "Mist", "rainy": "Regen", "pouring": "Stortregen", "hail": "Hagel", "snowy": "Sneeuw",
    "snowy-rainy": "Natte sneeuw", "lightning": "Onweer", "lightning-rainy": "Onweer met regen",
    "windy": "Wind", "windy-variant": "Wind en wolken", "exceptional": "Onbekend",
}


def schoon(tekst):
    return "".join(c for c in tekst if unicodedata.category(c) not in {"Cc", "Cf", "Cs"}).strip()[:80].rstrip()


def eis(goed):
    if not goed:
        raise ValueError


def controleer(c):
    from . import huis, muziek

    def entiteit(naam, domein):
        eis(re.fullmatch(r"(?:" + domein + r")\.[a-z0-9_]+", naam))

    verplicht = {"lampen", "alleen_lezen", "kamers", "luidsprekers", "zenders", "thermostaat"}
    eis(isinstance(c, dict) and verplicht <= c.keys() <= verplicht | {"stekkerlampen", "weer", "boodschappen", "agendas", "diner", "auto", "muziek", *huis.SLEUTELS})
    huis.controleer(c)
    if "muziek" in c:
        muziek.controleer(c["muziek"])
    if "auto" in c:
        a = c["auto"]
        eis(isinstance(a, dict) and {"accu", "aangesloten"} <= a.keys() <=
            {"accu", "bereik", "grens", "aangesloten", "laadt", "vermogen", "thuis", "binnen", "voorverwarmt",
             "status", "klaar", "gezien", "auto_accu", "auto_bereik", "auto_grens"})
        for veld, naam in a.items():
            entiteit(naam, "binary_sensor" if veld in ("aangesloten", "laadt", "thuis", "voorverwarmt")
                     else "input_datetime" if veld == "klaar" else "sensor")
    for veld in verplicht:
        eis(isinstance(c[veld], dict))
        if veld not in ("thermostaat", "zenders"):
            eis(all(re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", k) for k in c[veld]))
    eis(c["lampen"].keys().isdisjoint(c["alleen_lezen"]))
    # Lampen aan een stekker: alleen de met naam ingestelde schakelaars, alleen aan en uit.
    stekkers = c.get("stekkerlampen", {})
    eis(isinstance(stekkers, dict) and stekkers.keys().isdisjoint(c["lampen"].keys() | c["alleen_lezen"].keys()))
    for bord, groep in stekkers.items():
        eis(re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", bord) and isinstance(groep, list) and groep)
        for naam in groep:
            entiteit(naam, "switch")
    for veld, domein in [("lampen", "light"), ("alleen_lezen", "light|switch")]:
        for groep in c[veld].values():
            eis(isinstance(groep, list) and groep and len(set(groep)) == len(groep))
            for naam in groep:
                entiteit(naam, domein)
    bronnen = {"temperatuur": "sensor", "vochtigheid": "sensor", "aanwezigheid": "binary_sensor",
               "thermostaat": "climate"}
    for kamer in c["kamers"].values():
        for veld, naam in kamer.items():
            entiteit(naam, bronnen[veld])
    for naam in c["luidsprekers"].values():
        entiteit(naam, "media_player")
    eis(len(set(c["luidsprekers"].values())) == len(c["luidsprekers"]))
    for titel, z in c["zenders"].items():
        eis(titel and schoon(titel) == titel and isinstance(z, dict) and z.keys() == {"id", "type"})
        eis(all(isinstance(v, str) and v.strip() for v in z.values()))
    t = c["thermostaat"]
    eis(t.keys() == {"min", "max"} and 15 <= t["min"] <= t["max"] <= 23)
    for veld, domein in [("weer", "weather"), ("boodschappen", "todo"), ("diner", "calendar")]:
        if veld in c:
            entiteit(c[veld], domein)
    eis(isinstance(c.get("agendas", []), list))
    for naam in c.get("agendas", []):
        entiteit(naam, "calendar")
    return c


def staat(hass, naam):
    s = hass.states.get(naam)
    return s if s and s.state not in ("unavailable", "unknown") else None


def getal(x, laag=-90, hoog=100):
    try:
        if type(x) in (str, int, float) and laag <= float(x) <= hoog:
            return float(x)
    except (ValueError, OverflowError):
        pass
    return None


# De vaste lijst voor de auto: niets anders dan deze scripts, en geen vrije parameter (alleen een tijd of aan/uit).
AUTO_SCRIPTS = {"voorverwarmen": "auto_voorverwarmen", "stop": "auto_voorverwarmen_stop",
                "klaar_om": "auto_klaar_om", "klaar_om_wissen": "auto_klaar_om_wissen",
                "stoel_bestuurder": "auto_stoel_bestuurder", "stoel_bijrijder": "auto_stoel_bijrijder",
                "stuur": "auto_stuurverwarming", "ontdooien": "auto_ontdooien"}
AUTO_SCHAKELAARS = ("stoel_bestuurder", "stoel_bijrijder", "stuur", "ontdooien")


def extra_auto(hass, sensoren, nu):
    """Wat er bij komt als de autodienst er is; wat ontbreekt blijft weg."""
    uit = {}
    for veld in ("thuis", "voorverwarmt"):
        s = sensoren.get(veld)
        if s and s.state in ("on", "off"):
            uit[veld] = s.state == "on"
    s = sensoren.get("voorverwarmt")
    sinds = getattr(s, "last_changed", None)
    if uit.get("voorverwarmt") and sinds and sinds.utcoffset() is not None:
        uit["sinds"] = sinds.isoformat()
    s = sensoren.get("binnen")
    if s and (n := getal(s.state, -40, 80)) is not None:
        uit["binnen"] = n
    s = sensoren.get("status")
    if s and (tekst := schoon(s.state)):
        uit["status"] = tekst
    s = sensoren.get("klaar")
    if s and s.attributes.get("has_date") and s.attributes.get("has_time") and nu:
        try:
            tijd = lokaal(s.state)
        except ValueError:
            tijd = None
        if tijd and nu < tijd <= nu + timedelta(hours=36):
            uit["klaar"] = tijd.isoformat()
    # Is de status ingesteld maar weg, dan draait de autodienst niet: dan ook geen knoppen.
    dienst = "status" not in sensoren or sensoren["status"] is not None
    kan = [actie for actie, script in AUTO_SCRIPTS.items() if dienst and staat(hass, "script." + script)]
    # De stand hoort ingesteld te zijn maar is onbekend (oud of stoppen mislukt): niet nog eens aanzetten.
    if "voorverwarmt" in sensoren and "voorverwarmt" not in uit:
        kan = [actie for actie in kan if actie != "voorverwarmen"]
    if kan:
        uit["kan"] = kan
    return uit


# De uitlezing van de autodienst heeft vaste namen; een regel in de lijst mag ze vervangen.
AUTO_LEZING = {"gezien": "sensor.auto_gezien", "auto_accu": "sensor.auto_accu",
               "auto_bereik": "sensor.auto_bereik", "auto_grens": "sensor.auto_laadgrens"}


def auto(hass, bronnen, nu=None):
    if "status" in bronnen:  # de autodienst is ingesteld
        bronnen = {**AUTO_LEZING, **bronnen}
    sensoren = {k: staat(hass, naam) for k, naam in bronnen.items()}
    kabel = sensoren.get("aangesloten")
    if not kabel or kabel.state not in ("on", "off"):
        # Een mislukte stop moet altijd op het bord komen, ook als de rest onbekend is.
        s = sensoren.get("status")
        tekst = schoon(s.state) if s else None
        return {"status": tekst} if tekst and re.search("stop.*niet gelukt|niet gestopt", tekst, re.I) else None
    laden = sensoren.get("laadt")
    resultaat = dict(aangesloten=kabel.state == "on", laadt=bool(laden and laden.state == "on"),
                     **(extra_auto(hass, sensoren, nu) if bronnen else {}))
    for veld in ("accu", "bereik", "grens", "vermogen"):
        s = sensoren.get(veld)
        if not s:
            continue
        n = getal(s.state, 0, 100 if veld in ("accu", "grens") else float("inf"))
        if n is None or not isfinite(n):
            continue
        eenheid = s.attributes.get("unit_of_measurement")
        if veld == "vermogen":
            if eenheid not in ("W", "kW"):
                continue
            if eenheid == "W":
                n /= 1000
        elif eenheid not in (None, "km" if veld == "bereik" else "%"):
            continue
        resultaat[veld] = n
    if "gezien" in bronnen:
        uit_de_auto(sensoren, resultaat)
    else:
        resultaat.pop("tijd", None)  # zonder uitlezing van de auto is het meldmoment van evcc geen meting
    return resultaat


def uit_de_auto(sensoren, resultaat):
    """Aan de kabel mag evcc (een lopende meting); anders de laatste echte uitlezing van de auto, met dat tijdstip.

    Aan de kabel gaat er alleen een tijdstip mee als evcc hetzelfde zegt als de auto en er niet wordt geladen: dan
    is het dat van de uitlezing. Anders houdt het bord zelf bij wanneer de waarde veranderde.
    """
    gezien = sensoren.get("gezien")
    try:
        tijd = datetime.fromisoformat(gezien.state)
    except (AttributeError, ValueError):
        tijd = None
    if tijd and tijd.utcoffset() is None:
        tijd = None
    if resultaat["aangesloten"] and resultaat.get("accu"):
        resultaat.pop("tijd", None)  # het meldmoment van evcc is geen meting
        s = sensoren.get("auto_accu")
        n = getal(s.state, 0, 100) if s else None
        if tijd and not resultaat["laadt"] and n is not None and round(n) == round(resultaat["accu"]):
            resultaat["tijd"] = tijd.isoformat()
        return
    # Los van de kabel meldt evcc 0 of iets ouds: dat is geen meting.
    for veld in ("accu", "bereik", "grens", "tijd"):
        resultaat.pop(veld, None)
    if not tijd:
        return
    for veld in ("accu", "bereik", "grens"):
        s = sensoren.get("auto_" + veld)
        n = getal(s.state, 0, 2000 if veld == "bereik" else 100) if s else None
        if n is not None and (n or veld == "accu"):
            resultaat[veld] = n
            resultaat["tijd"] = tijd.isoformat()


def kamer(hass, bronnen):
    resultaat = {}
    for veld, naam in bronnen.items():
        s = staat(hass, naam)
        if not s:
            continue
        if veld == "thermostaat":
            nu = getal(s.attributes.get("current_temperature"))
            doel = getal(s.attributes.get("temperature"))
            if nu is not None and doel is not None:
                resultaat[veld] = dict(nu=nu, doel=doel)
        elif veld == "aanwezigheid":
            if s.state in ("on", "off"):
                resultaat[veld] = s.state == "on"
        elif (n := getal(s.state, 0 if veld == "vochtigheid" else -90)) is not None:
            resultaat[veld] = n
    return resultaat


def lamp(hass, namen, bedienbaar):
    groep = [staat(hass, naam) for naam in namen]
    if any(not s or s.state not in ("on", "off") for s in groep):
        return None
    aan = [s for s in groep if s.state == "on"]
    sterkste = 0
    for s in aan:
        waarde = s.attributes.get("brightness")
        sterkte = 255 if waarde is None else getal(waarde, 0, 255)
        if sterkte is None:
            return None
        sterkste = max(sterkste, sterkte)
    return dict(aan=bool(aan), sterkte=round(sterkste * 100 / 255), bedienbaar=bedienbaar)


def stekker(hass, namen):
    stand = lamp(hass, namen, True)
    return stand and dict(stand, dimbaar=False)


def speler(hass, naam, spelers):
    s = staat(hass, naam)
    if not s or (volume := getal(s.attributes.get("volume_level"), 0, 1)) is None:
        return None
    leden = s.attributes.get("group_members") or []
    titel = s.attributes.get("media_title")
    return dict(speelt=s.state == "playing", volume=round(volume * 100),
                nu=(schoon(titel) or None) if isinstance(titel, str) else None,
                ook=[k for k, v in spelers.items() if v != naam and v in leden])


def lokaal(tijd):
    # Sommige integraties (de stroomprijzen) zetten datetime-objecten in hun attributen, geen tekst.
    t = tijd if isinstance(tijd, datetime) else datetime.fromisoformat(tijd)
    return t.astimezone(ZONE) if t.tzinfo else t.replace(tzinfo=ZONE)


async def bron(hass, veld, namen, nu):
    if not namen:
        return None
    try:
        async def lees(domein, dienst, naam, **extra):
            eis(staat(hass, naam))
            antwoord = await hass.services.async_call(domein, dienst, dict(entity_id=naam, **extra),
                                                       blocking=True, return_response=True)
            return antwoord[naam]

        if veld == "boodschappen":
            regels = (await lees("todo", "get_items", namen, status=["needs_action"]))["items"]
            eis(isinstance(regels, list))
            return [tekst for r in regels if r.get("status", "needs_action") == "needs_action"
                    and (tekst := schoon(r["summary"]))][:100]
        if veld == "weer":
            s = staat(hass, namen)
            eis(s and s.attributes.get("temperature_unit", "°C") == "°C")
            graden = getal(s.attributes["temperature"], -90, 60)
            eis(graden is not None)
            dagen = {}
            for r in (await lees("weather", "get_forecasts", namen, type="daily"))["forecast"]:
                datum = lokaal(r["datetime"]).date()
                if 0 <= (datum - nu.date()).days < 3:
                    laag, hoog = getal(r["templow"]), getal(r["temperature"])
                    eis(laag <= hoog <= 60)
                    dagen[datum] = dict(datum=datum.isoformat(), stand=STAND.get(r.get("condition"), "Onbekend"),
                                        min=laag, max=hoog, regenkans=getal(r.get("precipitation_probability"), 0))
            return dict(stand=STAND.get(s.state, "Onbekend"), graden=graden, dagen=[dagen[d] for d in sorted(dagen)])

        start = nu.replace(hour=0, minute=0, second=0, microsecond=0)
        grens = start + timedelta(days=36)
        uniek = {}
        for naam in namen if veld == "agendas" else [namen]:
            data = await lees("calendar", "get_events", naam, start_date_time=start.isoformat(),
                              end_date_time=grens.isoformat())
            eis(isinstance(data["events"], list))
            for r in data["events"]:
                titel = schoon(r["summary"])
                a, b = lokaal(r["start"]), lokaal(r["end"])
                if not titel or a >= grens or b <= start:
                    continue
                datum = a.date().isoformat()
                hele_dag = len(r["start"]) == 10
                laatste = (b - timedelta(microseconds=1)).date().isoformat()
                afspraak = dict(titel=titel, datum=datum, totDatum=laatste if hele_dag or laatste > datum else None,
                                 begin=None if hele_dag else a.strftime("%H:%M"),
                                 einde=None if hele_dag else b.strftime("%H:%M"))
                if veld == "diner":
                    afspraak = dict(datum=datum, gerecht=titel)
                uniek[tuple(afspraak.values())] = afspraak
        return sorted(uniek.values(), key=lambda r: (r["datum"], r.get("begin") or "", r.get("titel", "")))[:200]
    except Exception:
        return None


async def bewaard(hass, veld, namen, nu, cache):
    """Weer, agenda en diner hoogstens eens per minuut opvragen (Mealie gaat over het netwerk); nooit langer dan 4 s."""
    sleutel = (veld, str(namen), nu.date())
    if cache is not None and sleutel in cache and timedelta(0) <= nu - cache[sleutel][0] < timedelta(seconds=60):
        return cache[sleutel][1]
    try:
        resultaat = await asyncio.wait_for(bron(hass, veld, namen, nu), 4)
    except asyncio.TimeoutError:
        return None
    if cache is not None and resultaat is not None and veld != "boodschappen":
        cache[sleutel] = (nu, resultaat)
    return resultaat


async def stand(hass, c, nu, cache=None):
    boodschappen, weer, afspraken, diner = await asyncio.gather(
        *(bewaard(hass, k, c.get(k), nu, cache) for k in ("boodschappen", "weer", "agendas", "diner")))
    return dict(versie=1, auto=auto(hass, c.get("auto", {}), nu), boodschappen=boodschappen, weer=weer, afspraken=afspraken, diner=diner,
                lampen={**{k: lamp(hass, v, veld == "lampen") for veld in ("lampen", "alleen_lezen")
                           for k, v in c[veld].items()},
                        **{k: stekker(hass, v) for k, v in c.get("stekkerlampen", {}).items()}},
                kamers={k: kamer(hass, v) for k, v in c["kamers"].items()},
                muziek={k: speler(hass, v, c["luidsprekers"]) for k, v in c["luidsprekers"].items()},
                zenders=list(c["zenders"]))


def heel(n, laag, hoog):
    return type(n) is int and laag <= n <= hoog


async def doe(hass, c, x, nu):
    async def stuur(naam, dienst, **extra):
        await hass.services.async_call(naam.split(".")[0], dienst, dict(entity_id=naam, **extra), blocking=True)

    basis = {"soort", "id"}
    if not isinstance(x, dict) or not isinstance(x.get("id"), str):
        return 400
    bord = x["id"]
    if x.get("soort") == "boodschap":
        tekst = x.get("tekst")
        if (x.keys() != basis | {"tekst"} or bord != "lijst" or not isinstance(tekst, str)
                or not 1 <= len(tekst) <= 80 or schoon(tekst) != tekst):
            return 400
        if not c.get("boodschappen"):
            return 404
        await stuur(c["boodschappen"], "add_item", item=tekst)
    elif x.get("soort") == "lamp":
        rgb = x.get("kleur", [0, 0, 0])
        if (not x.keys() <= basis | {"aan", "sterkte", "kleur"} or type(x.get("aan")) is not bool
                or not heel(x.get("sterkte", 100), 1, 100) or not isinstance(rgb, list)
                or len(rgb) != 3 or not all(heel(n, 0, 255) for n in rgb)):
            return 400
        if bord in c["alleen_lezen"]:
            return 403
        if bord in c.get("stekkerlampen", {}):
            for naam in c["stekkerlampen"][bord]:
                await stuur(naam, "turn_on" if x["aan"] else "turn_off")
            return 204
        if bord not in c["lampen"]:
            return 404
        for naam in c["lampen"][bord]:
            s = staat(hass, naam)
            modi = set(s.attributes.get("supported_color_modes") or []) if s else set()
            extra = {}
            if x["aan"]:
                if "sterkte" in x and modi & {"brightness", "color_temp", "white", "rgb", "rgbw", "rgbww", "hs", "xy"}:
                    extra["brightness_pct"] = x["sterkte"]
                if "kleur" in x and modi & {"rgb", "rgbw", "rgbww", "hs", "xy"}:
                    extra["rgb_color"] = rgb
            await stuur(naam, "turn_on" if x["aan"] else "turn_off", **extra)
    elif x.get("soort") == "auto":
        actie = x.get("actie")
        veld = "tijd" if actie == "klaar_om" else "aan" if actie in AUTO_SCHAKELAARS else None
        if (bord != "auto" or not isinstance(actie, str) or actie not in AUTO_SCRIPTS
                or x.keys() != basis | {"actie"} | ({veld} if veld else set())
                or veld == "aan" and type(x["aan"]) is not bool
                or veld == "tijd" and not (isinstance(x["tijd"], str)
                                           and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", x["tijd"]))):
            return 400
        if not c.get("auto") or not staat(hass, "script." + AUTO_SCRIPTS[actie]):
            return 404
        # Niet wachten: een slapende auto kan een halve minuut nodig hebben. Het bord ziet het resultaat in de stand.
        await hass.services.async_call("script", AUTO_SCRIPTS[actie], {veld: x[veld]} if veld else {}, blocking=False)
    elif x.get("soort") == "robot":
        from . import huis
        return await huis.doe(hass, c, x, nu)
    elif x.get("soort") == "thermostaat":
        n, t = x.get("doel"), c["thermostaat"]
        if (x.keys() != basis | {"doel"} or type(n) not in (int, float)
                or not t["min"] <= n <= t["max"] or n * 2 % 1):
            return 400
        naam = c["kamers"].get(bord, {}).get("thermostaat")
        if not naam:
            return 404
        await stuur(naam, "set_temperature", temperature=n)
    elif x.get("soort") == "muziek":
        actie = x.get("actie")
        if actie not in ("speel", "pauze", "volume", "kies", "groep") or x.get("nacht", True) is not True:
            return 400
        veld = {"volume": "volume", "kies": "titel", "groep": "ook"}.get(actie)
        if x.keys() - {"nacht"} != basis | {"actie"} | ({veld} if veld else set()):
            return 400
        spelers = c["luidsprekers"]
        ook = x.get("ook", [])
        if (not heel(x.get("volume", 0), 0, 40) or not isinstance(ook, list)
                or not all(isinstance(k, str) for k in ook) or len(set(ook)) != len(ook) or bord in ook
                or actie == "kies" and (not isinstance(x["titel"], str) or x["titel"] not in c["zenders"])):
            return 400
        if any(k not in spelers for k in [bord, *ook]):
            return 404
        naam = spelers[bord]

        def volume(v):
            s = staat(hass, v)
            return getal(s.attributes.get("volume_level"), 0, 1) if s else None

        if not 7 <= nu.hour < 23 and not x.get("nacht"):
            if actie in ("speel", "kies", "groep") or actie == "volume" and x["volume"] / 100 > (volume(naam) or 0):
                return 409
        if actie in ("speel", "kies", "groep") and (actie != "groep" or ook) and c.get("muziek"):
            # Hier is geen vraag te stellen: tv-geluid overnemen kan alleen in het muziekvenster.
            from .muziek import tv_bezet
            if bezet := tv_bezet(hass, c["muziek"]):
                s = staat(hass, naam)
                doel = [naam, *(spelers[k] for k in ook), *((s.attributes.get("group_members") or []) if s else [])]
                if next(s["sonos"] for s in c["muziek"]["spelers"] if s["id"] == bezet) in doel:
                    return 412
        if actie == "pauze":
            await stuur(naam, "media_pause")
        elif actie == "volume":
            await stuur(naam, "volume_set", volume_level=x["volume"] / 100)
        else:
            leden = [spelers[k] for k in ook]
            if actie == "groep":
                if not leden:
                    await stuur(naam, "unjoin")
                    return 204
                if any(volume(v) is None for v in [naam, *leden]):
                    return 502
                for v in [naam, *leden]:
                    await stuur(v, "unjoin")
            else:
                s = staat(hass, naam)
                leden = list(s.attributes.get("group_members") or []) if s else []
                if not set(leden) <= set(spelers.values()):
                    return 403
            for v in dict.fromkeys([naam, *leden]):
                niveau = volume(v)
                if niveau is None:
                    return 502
                if niveau > .4:
                    await stuur(v, "volume_set", volume_level=.4)
            if actie == "groep":
                await stuur(naam, "join", group_members=leden)
            elif actie == "speel":
                await stuur(naam, "media_play")
            else:
                z = c["zenders"][x["titel"]]
                await stuur(naam, "play_media", media_content_id=z["id"], media_content_type=z["type"])
    else:
        return 400
    return 204


async def async_setup(hass, config):
    from . import muziek
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView
    from homeassistant.helpers.network import is_cloud_connection

    cfg = config.get("gezinsbord")
    if (not isinstance(cfg, dict) or cfg.keys() != {"token", "bestand"}
            or not isinstance(cfg["token"], str) or len(cfg["token"].strip()) < 32
            or not isinstance(cfg["bestand"], str) or Path(cfg["bestand"]).is_absolute()):
        return False
    mapnaam = Path(hass.config.path())
    pad = mapnaam / cfg["bestand"]
    slot = asyncio.Lock()
    versie = instelling = None
    cache = {}

    def merk():
        eis(pad.resolve().is_relative_to(mapnaam.resolve()))
        return pad.stat().st_mtime_ns

    def lees():
        return controleer(json.loads(pad.read_text(encoding="utf-8")))

    async def herlees():
        nonlocal versie, instelling
        async with slot:
            try:
                tijd = await hass.async_add_executor_job(merk)
                if tijd != versie:
                    versie = tijd  # ook na een fout: een stuk bestand een keer melden, niet bij elke aanvraag
                    instelling = await hass.async_add_executor_job(lees)
            except Exception:
                LOG.error("Ongeldig of onleesbaar bestand voor gezinsbord")
            return instelling

    if not await herlees():
        return False

    def toegang(request):
        return hmac.compare_digest(request.headers.get("Authorization", "").encode("utf-8", "surrogateescape"),
                                   ("Bearer " + cfg["token"]).encode())

    def van_thuis(request):
        """Alleen vanaf het eigen netwerk; niet via Nabu Casa, ook niet met de juiste sleutel."""
        try:
            adres = ip_address(request.remote)
        except (TypeError, ValueError):
            return False
        return (adres.is_private or adres.is_loopback) and not is_cloud_connection(hass)

    class Stand(HomeAssistantView):
        url = "/api/gezinsbord/stand"
        name = "api:gezinsbord:stand"
        requires_auth = False

        async def get(self, request):
            if not van_thuis(request):
                return web.Response(status=403)
            if not toegang(request):
                return web.Response(status=401)
            c, nu = await herlees(), datetime.now(ZONE)
            uit = await stand(hass, c, nu, cache)
            # Extra velden alleen op verzoek: oudere borden weigeren onbekende velden.
            if getattr(request, "query", {}).get("v") == "2":
                from . import huis
                uit = await huis.vul(hass, c, uit, nu, cache)
            return self.json(uit, headers={"Cache-Control": "no-store"})

    class Doe(HomeAssistantView):
        url = "/api/gezinsbord/doe"
        name = "api:gezinsbord:doe"
        requires_auth = False

        async def post(self, request):
            if not van_thuis(request):
                return web.Response(status=403)
            if not toegang(request):
                return web.Response(status=401)
            if request.content_type != "application/json":
                return web.Response(status=400)
            try:
                try:
                    await request.content.readexactly(2049)
                    return web.Response(status=400)
                except asyncio.IncompleteReadError as einde:
                    x = json.loads(einde.partial.decode())
            except (ValueError, RecursionError):
                return web.Response(status=400)
            try:
                code = await doe(hass, await herlees(), x, datetime.now(ZONE))
            except Exception:
                code = 502
            return web.Response(status=code)

    hass.http.register_view(Stand())
    hass.http.register_view(Doe())
    muziek.registreer(hass, herlees, van_thuis, toegang)
    return True
