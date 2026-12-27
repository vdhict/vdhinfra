"""Muziek voor het keukenbord. Alleen Home Assistant kent de adressen en de bronnen."""
import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import zip_longest
import json
import re
from urllib.parse import urlsplit

from . import ZONE, eis, getal, heel, schoon, staat

MA = "music_assistant"
SOORTEN = {"artist": "artists", "album": "albums", "track": "tracks", "playlist": "playlists", "radio": "radio"}
TOETSEN = {"verder": "media_play", "pauze": "media_pause", "volgende": "media_next_track",
           "vorige": "media_previous_track"}
VELDEN = {**dict.fromkeys((*TOETSEN, "plaat"), {"id"}), "groep": {"id", "ook"}, "volume": {"id", "volume"},
          "speel": {"id", "sleutel"}}
MAX_BEELD = 700 * 1024
STILTE = timedelta(minutes=5)  # zo lang blijft een gepauzeerde plaat "de plaat", voor het omdraaien


class Nacht(Exception):
    """Het werd nacht tijdens een opdracht met meerdere stappen."""


def tekst(s, lengte):
    return isinstance(s, str) and 1 <= len(s) <= lengte and schoon(s) == s


def controleer(c):
    eis(isinstance(c, dict) and c.keys() in ({"spelers"}, {"spelers", "platenspeler"}))
    eis(isinstance(c["spelers"], list) and c["spelers"])
    ids, namen = set(), set()
    for s in c["spelers"]:
        eis(isinstance(s, dict) and s.keys() == {"id", "naam", "waar", "sonos", "ma"})
        eis(isinstance(s["id"], str) and re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", s["id"]) and s["id"] not in ids)
        ids.add(s["id"])
        eis(tekst(s["naam"], 40) and s["waar"] in ("beneden", "buiten", "boven"))
        for naam in (s["sonos"], s["ma"]):
            eis(isinstance(naam, str) and re.fullmatch(r"media_player\.[a-z0-9_]+", naam) and naam not in namen)
            namen.add(naam)
    if "platenspeler" in c:
        p = c["platenspeler"]
        # De versterker en de Port blijven altijd aan: het bord schakelt ze niet. `stekkers` en `mee` uit een oudere
        # lijst mogen blijven staan en doen niets.
        eis(isinstance(p, dict) and p.keys() - {"stekkers", "mee", "tv"} == {"id", "bron"})
        eis(isinstance(p["id"], str) and p["id"] in ids and tekst(p["bron"], 80))
        if "tv" in p:
            tv = p["tv"]
            eis(isinstance(tv, dict) and tv.keys() == {"id", "entiteit"} and tv["id"] in ids and tv["id"] != p["id"])
            eis(isinstance(tv["entiteit"], str) and re.fullmatch(r"media_player\.[a-z0-9_]+", tv["entiteit"]))


def naam(s):
    return schoon(s) if isinstance(s, str) and "://" not in s else ""


def beeld(item):
    foto = item.get("image")
    if isinstance(foto, dict):
        foto = foto.get("path") or foto.get("url")
    return foto if isinstance(foto, str) else ""


def herkomst(url):
    u = urlsplit(url)
    eis(u.scheme in ("https", "http") and u.hostname and u.username is None and "\\" not in url)
    eis(all(ord(t) > 32 for t in url))
    return u.scheme, u.hostname, u.port if u.port is not None else (443 if u.scheme == "https" else 80)


def toegestaan(url, eigen):
    try:
        soort, host, poort = herkomst(url)
        if soort == "https" and (host == "assets.fanart.tv" or
                                 host.endswith((".mzstatic.com", ".scdn.co", ".spotifycdn.com", ".tunein.com"))):
            return True
        return (soort, host, poort) == herkomst(eigen)
    except (ValueError, TypeError):
        return False


async def haal_beeld(sessie, url):
    if urlsplit(url).hostname.endswith(".mzstatic.com"):
        url = url.replace("/1000x1000bb.", "/300x300bb.")
    async with sessie.get(url, allow_redirects=False, timeout=5) as r:
        eis(r.status == 200 and r.content_type in ("image/jpeg", "image/png", "image/webp"))
        inhoud = bytearray()
        async for stuk in r.content.iter_chunked(16384):
            eis(len(inhoud) + len(stuk) <= MAX_BEELD)
            inhoud.extend(stuk)
        eis(inhoud)
        return bytes(inhoud), r.content_type


def tv_bezet(hass, c):
    """De id van de speaker waar nu tv-geluid uit komt. De bron blijft ook op TV staan als de tv uit is."""
    t = ((c or {}).get("platenspeler") or {}).get("tv")
    if not t:
        return None
    sonos = next(s["sonos"] for s in c["spelers"] if s["id"] == t["id"])
    s, tv = staat(hass, sonos), staat(hass, t["entiteit"])
    aan = (s and s.state == "playing" and s.attributes.get("source") == "TV"
           and tv and tv.state not in ("off", "standby"))
    return t["id"] if aan else None


class Muziek:
    def __init__(self, hass, c):
        self.hass = hass
        self.c = c
        self.spelers = {s["id"]: s for s in c["spelers"]}
        self.ids = {s["sonos"]: s["id"] for s in c["spelers"]}
        self.plaat = c.get("platenspeler")
        self.kaart = {}

    def bron(self):
        # Alleen een geladen koppeling: een genegeerde ontdekking staat ook in de lijst en geeft fouten.
        return self.hass.config_entries.async_loaded_entries(MA)[0]

    def onthoud(self, uri, soort, foto):
        sleutel = sha256((uri or foto).encode()).hexdigest()[:16]
        self.kaart[sleutel] = (uri, soort, foto)
        if len(self.kaart) > 500:
            del self.kaart[next(iter(self.kaart))]
        return sleutel

    def item(self, r):
        uri, soort, titel = r.get("uri"), r.get("media_type"), naam(r.get("name"))
        if not isinstance(uri, str) or not uri or soort not in SOORTEN or not titel:
            return None
        artiesten = [naam(a.get("name") if isinstance(a, dict) else a) for a in r.get("artists") or []]
        foto = beeld(r)
        return dict(sleutel=self.onthoud(uri, soort, foto), soort=soort, naam=titel,
                    sub=schoon(", ".join(filter(None, artiesten))), hoes=bool(foto))

    async def vraag(self, dienst, **data):
        return await self.hass.services.async_call(MA, dienst, data, blocking=True, return_response=True)

    async def vind(self, tekst):
        r = await self.vraag("search", config_entry_id=self.bron().entry_id, name=tekst,
                             limit=8, media_type=list(SOORTEN))
        return [v for veld in SOORTEN.values() for v in r.get(veld, [])[:8]]

    async def lijst(self, welke):
        recent, favoriet = welke == "recent", welke == "favorieten"
        soorten = ("playlist", "radio", "album", "track") if recent else (
            SOORTEN if favoriet else ["radio" if welke == "zenders" else "playlist"])
        aantal = 6 if recent else 8 if favoriet else 40
        volgorde = "last_played_desc" if recent or welke == "lijsten" else "name"
        bron = self.bron().entry_id

        async def lees(soort):
            r = await self.vraag("get_library", config_entry_id=bron, media_type=soort, limit=aantal,
                                 order_by=volgorde, favorite=favoriet)
            return r["items"][:aantal]

        rijen = await asyncio.gather(*(lees(k) for k in soorten))
        return [v for rij in zip_longest(*rijen) for v in rij if v]

    def speler(self, k):
        return staat(self.hass, self.spelers[k]["sonos"])

    def groep(self, s):
        return (s.attributes.get("group_members") or []) if s else []

    def lijn(self):
        """De stroom van de lijningang van de Port, herkenbaar aan zijn Sonos-nummer uit het register."""
        try:
            from homeassistant.helpers.entity_registry import async_get
            uid = async_get(self.hass).async_get(self.spelers[self.plaat["id"]]["sonos"]).unique_id
            return "x-rincon-stream:" + uid if uid else None
        except Exception:
            return None

    def op_plaat(self, k, s):
        if not s or not self.plaat:
            return False
        bron = self.plaat["bron"]
        # Sonos start de plaat ook zelf (autoplay): dan speelt een kamer de stroom van de Port, die zelf idle blijft.
        stroom = str(s.attributes.get("media_content_id") or "").removesuffix(":0")  # Sonos zet er ":0" achter
        return (bool(lijn := self.lijn()) and stroom == lijn or
                bron in (s.attributes.get("source"), s.attributes.get("media_title")) or
                k == self.plaat["id"] and s.attributes.get("source") == "Line-in")

    def favorieten(self):
        """De eigen Sonos-favorieten staan als bron op elke speaker; de eerste die ze noemt is genoeg."""
        vast = ("Line-in", "TV", (self.plaat or {}).get("bron"))
        for k in self.spelers:
            s = self.speler(k)
            eigen = [b for b in (s and s.attributes.get("source_list")) or [] if b not in vast and naam(b)]
            if eigen:
                return [dict(sleutel=self.onthoud("sonos:" + b, "favoriet", None), soort="favoriet",
                             naam=naam(b), sub="", hoes=False) for b in eigen[:20]]
        return []

    def tv_aan(self):
        return bool(tv_bezet(self.hass, self.c))

    async def hoes(self, ma):
        try:
            r = await asyncio.wait_for(self.vraag("get_queue", entity_id=ma), 3)
            v = r.get(ma, r)["current_item"]["media_item"]
            if foto := beeld(v):
                return self.onthoud(v.get("uri"), v.get("media_type"), foto)
        except Exception:
            pass
        return None

    async def stand(self):
        async def lees(k, m):
            s = self.speler(k)
            a = s.attributes if s else {}
            speelt = bool(s and s.state == "playing")
            leden = self.groep(s)
            stil = (s is not None and s.state == "paused" and (sinds := getattr(s, "last_changed", None)) is not None
                    and datetime.now(ZONE) - sinds < STILTE)
            titel = "Platenspeler" if (speelt or stil) and self.op_plaat(k, s) else naam(a.get("media_title"))
            return dict(id=k, naam=m["naam"], waar=m["waar"], beschikbaar=bool(s), speelt=speelt,
                        volume=round(100 * (getal(a.get("volume_level"), 0, 1) or 0)),
                        titel=titel, artiest=naam(a.get("media_artist")),
                        ook=[i for v, i in self.ids.items() if i != k and v in leden],
                        verderop=any(v not in self.ids for v in leden),
                        hoes=await self.hoes(m["ma"]) if speelt and titel != "Platenspeler" else None)

        spelers = await asyncio.gather(*(lees(k, m) for k, m in self.spelers.items()))
        plaat = None
        if p := self.plaat:
            # `stroom` en `start` zijn vast: een ouder bord verwacht ze nog. Het bord schakelt geen stroom.
            plaat = dict(id=p["id"], stroom="aan", klaar=bool(self.speler(p["id"])), start=None, tv=self.tv_aan())
        return dict(spelers=spelers, platenspeler=plaat)

    async def opdracht(self, x, nu=None):
        if not isinstance(x, dict) or not isinstance(actie := x.get("actie"), str):
            return 400
        if actie == "zoek":
            if x.keys() != {"actie", "tekst"} or not tekst(x["tekst"], 60):
                return 400
            rijen = await asyncio.wait_for(self.vind(x["tekst"]), 10)
            return dict(items=[i for v in rijen if (i := self.item(v))])
        if actie == "lijst":
            if x.keys() != {"actie", "welke"} or x["welke"] not in ("recent", "favorieten", "zenders", "lijsten"):
                return 400
            rijen = await asyncio.wait_for(self.lijst(x["welke"]), 10)
            eigen = self.favorieten() if x["welke"] == "favorieten" else []
            return dict(items=eigen + [i for v in rijen if (i := self.item(v))])

        if (actie not in VELDEN or x.keys() - {"nacht", "tv"} != VELDEN[actie] | {"actie"}
                or x.get("nacht", True) is not True or x.get("tv", True) is not True):
            return 400
        def nacht():
            tijd = nu.astimezone(ZONE) if nu else datetime.now(ZONE)
            return not 7 <= tijd.hour < 23 and not x.get("nacht")

        p = self.plaat
        k, ook = x["id"], x.get("ook", [])
        if (not isinstance(k, str) or not isinstance(ook, list) or not all(isinstance(i, str) for i in ook)
                or len(set(ook)) != len(ook) or k in ook or not heel(x.get("volume", 0), 0, 40)
                or not isinstance(x.get("sleutel", ""), str)):
            return 400
        if any(i not in self.spelers for i in [k, *ook]) or actie == "plaat" and not p:
            return 404
        if actie == "speel":
            uri, soort, _ = self.kaart.get(x["sleutel"], (None, None, None))
            if not uri or soort not in SOORTEN and soort != "favoriet":
                return 404
        s = self.speler(k)
        if not s or any(not self.speler(i) for i in ook):
            return 502
        geluid = actie != "pauze" and (actie != "volume" or
                  x["volume"] / 100 > (getal(s.attributes.get("volume_level"), 0, 1) or 0))
        if geluid and nacht():
            return 409

        async def stuur(i, dienst, **extra):
            if geluid and nacht():
                raise Nacht
            data = dict(entity_id=self.spelers[i]["sonos"], **extra)
            await self.hass.services.async_call("media_player", dienst, data, blocking=True)

        if actie == "volume":
            await stuur(k, "volume_set", volume_level=x["volume"] / 100)
            return 204
        if actie == "pauze":
            await stuur(k, TOETSEN[actie])
            return 204
        groep = self.groep(s)
        if any(v not in self.ids for v in groep):
            return 403
        # Tv-geluid overnemen kan alleen met een bevestiging, net als geluid in de nacht.
        if (bezet := tv_bezet(self.hass, self.c)) and not x.get("tv"):
            leden = {k, *(self.ids[v] for v in groep)}
            vraag = {k, *ook}
            # Bij groeperen raakt de woonkamer de tv kwijt als ze een (nieuwe) leider of kamers krijgt, of eraf gaat.
            if (actie == "groep" and (bezet in ook and not vraag < leden or bezet == k and not vraag <= leden
                                      or bezet in leden - vraag)
                    or actie in ("speel", "plaat", "verder", "volgende", "vorige") and bezet in leden):
                return 412
        weg = []
        if actie == "groep" and len(groep) > 1:
            leider, leden = self.ids[groep[0]], [self.ids[v] for v in groep]
            if {k, *ook} < set(leden):
                # Alleen kamers eraf: de rest blijft zoals hij is en speelt door, ook als de leider eraf gaat.
                weg = [i for i in leden[1:] + leden[:1] if i not in (k, *ook)]
            elif leider in (k, *ook) and leider != k and self.op_plaat(leider, self.speler(leider)):
                # Bij een plaat nooit van leider wisselen: dat onderbreekt hem.
                k, ook, s = leider, [i for i in (k, *ook) if i != leider], self.speler(leider)
        if actie == "plaat":
            bron = "Line-in" if k == p["id"] else p["bron"]
            bronnen = s.attributes.get("source_list")
            if not self.speler(p["id"]) or not isinstance(bronnen, (list, tuple)) or bron not in bronnen:
                return 502
        if actie == "speel" and soort == "favoriet":
            bronnen = s.attributes.get("source_list")
            if not isinstance(bronnen, (list, tuple)) or uri[6:] not in bronnen:
                return 502

        huidig = [self.ids[v] for v in groep if self.ids[v] != k]
        gewenst = ook if actie == "groep" else huidig
        if any(v not in self.ids for i in gewenst for v in self.groep(self.speler(i))):
            return 403
        zachter = []
        for i in [k, *gewenst]:
            if lid := self.speler(i):
                volume = getal(lid.attributes.get("volume_level"), 0, 1)
                if volume is None:
                    return 502
                if volume > .4:
                    zachter.append(i)
        for i in zachter:
            await stuur(i, "volume_set", volume_level=.4)
        if weg:
            for i in weg:
                await stuur(i, "unjoin")
        elif actie == "groep":
            for i in huidig:
                if i not in ook:
                    await stuur(i, "unjoin")
            # Sonos vermeldt de leider als eerste. Maak de gekozen volger eerst zelfstandig.
            wissel = groep and groep[0] != self.spelers[k]["sonos"] and any(i in ook for i in huidig)
            if wissel:
                await stuur(k, "unjoin")
            nieuw = [i for i in ook if wissel or i not in huidig]
            for i in nieuw:
                if i not in huidig and len(self.groep(self.speler(i))) > 1:
                    await stuur(i, "unjoin")
            if nieuw:
                await stuur(k, "join", group_members=[self.spelers[i]["sonos"] for i in nieuw])
        elif actie == "speel":
            if nacht():
                return 409
            if soort == "favoriet":
                await stuur(k, "select_source", source=uri[6:])
                return 204
            data = dict(entity_id=self.spelers[k]["ma"], media_id=uri, media_type=soort, enqueue="replace")
            await self.hass.services.async_call(MA, "play_media", data, blocking=True)
        elif actie == "plaat":
            await stuur(k, "select_source", source=bron)
        else:
            await stuur(k, TOETSEN[actie])
        return 204


def registreer(hass, herlees, van_thuis, toegang):
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    muziek = None

    async def open_muziek(request):
        nonlocal muziek
        if not van_thuis(request):
            return 403
        if not toegang(request):
            return 401
        c = (await herlees()).get("muziek")
        if not c:
            muziek = None
            return 404
        if not muziek or muziek.c is not c:
            muziek = Muziek(hass, c)
        return muziek

    class Spelers(HomeAssistantView):
        url = "/api/gezinsbord/muziek"
        name = "api:gezinsbord:muziek"
        requires_auth = False

        async def get(self, request):
            m = await open_muziek(request)
            if isinstance(m, int):
                return web.Response(status=m)
            try:
                return self.json(await m.stand(), headers={"Cache-Control": "no-store"})
            except Exception:
                return web.Response(status=502)

        async def post(self, request):
            m = await open_muziek(request)
            if isinstance(m, int):
                return web.Response(status=m)
            if request.content_type != "application/json":
                return web.Response(status=400)
            try:
                await request.content.readexactly(2049)
                return web.Response(status=400)
            except asyncio.IncompleteReadError as einde:
                try:
                    x = json.loads(einde.partial.decode())
                except (ValueError, RecursionError):
                    return web.Response(status=400)
            try:
                r = await m.opdracht(x)
                if isinstance(r, int):
                    return web.Response(status=r)
                return self.json(r, headers={"Cache-Control": "no-store"})
            except Nacht:
                return web.Response(status=409)
            except Exception:
                return web.Response(status=502)

    class Hoes(HomeAssistantView):
        url = "/api/gezinsbord/hoes/{sleutel}"
        name = "api:gezinsbord:hoes"
        requires_auth = False

        async def get(self, request, sleutel):
            m = await open_muziek(request)
            if isinstance(m, int):
                return web.Response(status=m)
            foto = m.kaart.get(sleutel, (None, None, None))[2]
            if not foto:
                return web.Response(status=404)
            try:
                if not toegestaan(foto, m.bron().data.get("url", "")):
                    return web.Response(status=404)
                from homeassistant.helpers.aiohttp_client import async_get_clientsession
                data, soort = await haal_beeld(async_get_clientsession(hass), foto)
                return web.Response(body=data, content_type=soort, headers={"Cache-Control": "private, max-age=86400"})
            except Exception:
                return web.Response(status=502)

    hass.http.register_view(Spelers())
    hass.http.register_view(Hoes())
