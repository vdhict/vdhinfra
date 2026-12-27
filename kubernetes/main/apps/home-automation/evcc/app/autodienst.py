import base64
import hmac
import http.client
import json
import logging
import math
import os
import sqlite3
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

GRENZEN = {"vandaag": 60, "maand": 1000, "wekken_vandaag": 8, "wekken_maand": 60}
STOELEN = ("bestuurder", "bijrijder")
SCHAKELAARS = {"ontdooien": "set_preconditioning_max",
               "stuur": "remote_steering_wheel_heater_request"}
ACTIES = {"ververs", "klimaat_aan", "klimaat_uit", "temperatuur", "stoel", *SCHAKELAARS}
STOP = {"klimaat_uit", "autostop"}
MISLUKT = "Stoppen is niet gelukt, kijk in de Tesla-app"
VERS_KLIMAAT, VERS_BINNEN = 35 * 60, 60 * 60  # ouder is onbekend
VERS_THUIS = 7 * 86400  # thuis geparkeerd blijft thuis; dit is alleen de uiterste houdbaarheid
TUSSEN, KLOK = 600, 3 * 3600
NAKIJK = (180, 600)  # na een weggevallen wifi zonder antwoord: nog twee keer kijken (nooit wekken)
LEESRUIMTE = {"vandaag": 45, "maand": 900}  # daarboven niet meer uitlezen: de rest is voor voorverwarmen
REDENEN = ("wifi_weg", "wifi_weg_na", "km", "klok")
OPGEVEN = 3 * 3600  # harde eindtijd voor stoppogingen na de stoptijd


class Fout(Exception):
    pass


class Verlopen(Fout):
    pass


def geldig(actie, p):
    def getal(k, laag, hoog):
        return type(p.get(k)) in (int, float) and laag <= p[k] <= hoog

    if type(p) is not dict:
        return False
    if actie == "ververs":
        rest = {k: w for k, w in p.items() if k != "reden"}
        if "reden" in p and p["reden"] not in REDENEN:
            return False
        return not rest or (set(rest) == {"home_lat", "home_lon"} and getal("home_lat", -90, 90)
                            and getal("home_lon", -180, 180))
    if actie in ("klimaat_aan", "temperatuur"):
        return (actie == "klimaat_aan" and not p) or (len(p) == 1 and getal("graden", 18, 24))
    if actie == "stoel":
        return (len(p) == 2 and p.get("stoel") in STOELEN
                and type(p.get("stand")) is int and 0 <= p["stand"] <= 3)
    if actie in SCHAKELAARS:
        return len(p) == 1 and type(p.get("aan")) is bool
    return actie == "klimaat_uit" and not p


def iso(t):
    return datetime.fromtimestamp(t).astimezone().isoformat()


def thuis(huis, positie):
    if not huis or not isinstance(positie, dict):
        return None
    x, y = positie.get("latitude"), positie.get("longitude")
    if type(x) not in (int, float) or type(y) not in (int, float):
        return None
    a, b, c, d = map(math.radians, (*huis, x, y))
    h = math.sin((a-c)/2)**2 + math.cos(a)*math.cos(c)*math.sin((b-d)/2)**2
    return h < math.sin(100 / 6371000)**2


def transport(methode, pad, token, body):
    url = urlsplit(os.getenv("PROXY_URL", "https://tesla-proxy.bluejungle.net"))
    if url.scheme != "https":
        raise Fout("HTTPS vereist")
    verbinding = http.client.HTTPSConnection(url.netloc, timeout=30)
    try:
        headers = {"Authorization": "Bearer " + token}
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body)
        verbinding.request(methode, url.path.rstrip("/") + pad, body, headers)
        antwoord = verbinding.getresponse()
        return antwoord.status, antwoord.read()
    finally:
        verbinding.close()


def toegang():
    """Alleen het toegangstoken van evcc, alleen-lezen en op zijn plek (geen kopie van de database).
    json_extract haalt precies dat veld op: het verversingstoken komt niet in deze dienst."""
    pad = os.getenv("EVCC_DB", "/evcc/evcc.db")
    try:
        db = sqlite3.connect("file:" + quote(pad) + "?mode=ro", uri=True, timeout=5)
        try:
            rij = db.execute("select json_extract(value,'$.access_token') from settings "
                             "where key like 'tesla-command.%'").fetchone()
        finally:
            db.close()
        deel = rij[0].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(deel + "==="))
        verloopt, scopes = claims["exp"], claims.get("scp", [])
    except Exception:
        # nooit de oorspronkelijke fout doorgeven: daar kan inhoud in staan
        raise Fout("Token van evcc niet leesbaar") from None
    if not verloopt > time.time() + 30:
        raise Verlopen("evcc heeft geen vers token")
    return rij[0], "vehicle_location" in (scopes.split() if isinstance(scopes, str) else scopes)


def evcc_ververs():
    """Laat evcc de auto een keer lezen (wekt niet); evcc ververst dan zelf zijn token."""
    url = urlsplit(os.getenv("EVCC_URL", "http://127.0.0.1:7070"))
    verbinding = http.client.HTTPConnection(url.netloc, timeout=30)
    try:
        verbinding.request("POST", "/api/loadpoints/1/vehicle/tesla")
        verbinding.getresponse().read()
    finally:
        verbinding.close()


def evcc_aangesloten():
    """Hangt er een auto aan onze eigen lader? Alleen evcc vragen: geen aanroep naar Tesla. Onbekend is None."""
    url = urlsplit(os.getenv("EVCC_URL", "http://127.0.0.1:7070"))
    try:
        verbinding = http.client.HTTPConnection(url.netloc, timeout=3)
        try:
            verbinding.request("GET", "/api/state")
            data = json.loads(verbinding.getresponse().read())
        finally:
            verbinding.close()
        punten = data.get("result", data)["loadpoints"]
        return any(punt.get("connected") is True for punt in punten)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return None


class Dienst:
    def __init__(self, bestand, vin, stuur=transport, ververs=evcc_ververs, eigen_kabel=evcc_aangesloten):
        self.bestand, self.stuur, self.ververs = Path(bestand), stuur, ververs
        self.eigen_kabel = eigen_kabel
        self.pad = "/api/1/vehicles/" + quote(vin, safe="")
        self.slot = threading.Condition()
        self.taak = self.huis = None
        self.locatie = False
        self.stop_wacht = False
        self.s = dict(accu=None, bereik_km=None, binnen_c=None, klimaat=None, kabel=None,
                      gezien=None, laadt=None, grens=None, doel_c=22, stopt_om=None, stoel_bestuurder=0,
                      stoel_bijrijder=0, ontdooien=False, stuur=False, thuis=None, melding="", stop_mislukt=False)
        self.meta = dict(poging=0, opnieuw=0, fouten=0, evcc=0, km=None,
                         klimaat_tijd=0, binnen_tijd=0, thuis_tijd=0,
                         gelezen=0, nakijk=0, nakijken=0, thuis_km=None)
        self.stoppen, self.codes = False, []
        self.begin, self.gemeld = 0, 0  # een vertrekmelding tijdens een lezing blijft staan
        try:
            data = json.loads(self.bestand.read_text())
            self.meta.update(data["intern"])
            self.s.update(data["status"])
        except (OSError, ValueError, KeyError, TypeError):
            pass  # geen of kapotte staat: niet omvallen, want dan is ook evcc niet klaar
        if self.s["melding"] == "Auto niet online":
            self.s["melding"] = "Slaapt"  # oude tekst van voor deze versie
        try:
            self.dagwissel()
        except OSError:
            pass  # niet omvallen: dan is ook de evcc-pod niet klaar

    def bewaar(self, **wijzigingen):
        with self.slot:
            self.s.update(wijzigingen)
            tmp = self.bestand.with_name(self.bestand.name + ".tmp")
            tmp.write_text(json.dumps(dict(status=self.s, intern=self.meta)))
            tmp.replace(self.bestand)

    def dagwissel(self):
        dag = time.strftime("%Y-%m-%d")
        if dag != self.meta.get("dag"):
            if dag[:7] != self.meta.get("dag", "")[:7]:
                self.s.update(maand=0, wekken_maand=0)
            self.meta["dag"] = dag
            self.bewaar(vandaag=0, wekken_vandaag=0)

    def grens(self, wekken=True):
        return next((k for k, n in GRENZEN.items() if self.s[k] >= n
                     and (wekken or not k.startswith("wekken"))), None)

    def tel(self, wekken=False):
        """Een betaalde aanroep: eerst de kap, dan tellen. Stoppen wordt nooit geblokkeerd."""
        with self.slot:
            self.dagwissel()
            grens = self.grens(wekken)
            if grens and not self.stoppen:
                raise Fout("Limiet bereikt voor " + grens.replace("_", " "))
            for k in GRENZEN:
                if wekken or not k.startswith("wekken"):
                    self.s[k] += 1
            self.bewaar()

    def token(self):
        try:
            return toegang()
        except Verlopen:
            if time.time() - self.meta["evcc"] < 300:
                raise
            self.tel()
            self.meta["evcc"] = time.time()
            self.ververs()
            for _ in range(15):
                try:
                    return toegang()
                except Verlopen:
                    time.sleep(2)
            raise

    def thuis_door_kabel(self):
        """Kabel aan de eigen lader is altijd thuis; die stand blijft na het loskoppelen staan."""
        if not self.eigen_kabel():
            return
        with self.slot:
            nu = time.time()
            if self.s["thuis"] is not True or nu - self.meta["thuis_tijd"] > TUSSEN:
                self.meta.update(thuis_tijd=nu, thuis_km=None, nakijk=0)
                self.bewaar(thuis=True)

    def status(self):
        self.thuis_door_kabel()
        with self.slot:
            self.dagwissel()
            s, nu = dict(self.s), time.time()
            # een oude stand is geen stand: liever onbekend dan "verwarmt" of "thuis"
            te_laat = s["stopt_om"] and nu >= datetime.fromisoformat(s["stopt_om"]).timestamp()
            if s["stop_mislukt"] or (s["klimaat"] == "aan"
                                     and (te_laat or nu - self.meta["klimaat_tijd"] > VERS_KLIMAAT)):
                s["klimaat"] = None
            if nu - self.meta["binnen_tijd"] > VERS_BINNEN:
                s["binnen_c"] = None
            if nu - self.meta["thuis_tijd"] > VERS_THUIS:
                s["thuis"] = None
            if s["stop_mislukt"]:
                s["melding"] = MISLUKT  # latere meldingen mogen dit niet wegschrijven
            return dict(s, bezig=self.taak is not None, kap=bool(self.grens()))

    def tesla(self, naam="", **p):
        opdrachten = ("auto_conditioning_start", "auto_conditioning_stop", *SCHAKELAARS.values(),
                      "set_temps", "remote_seat_heater_request")
        if naam not in (*opdrachten, "", "wake_up", "vehicle_data"):
            raise Fout("Opdracht geweigerd")
        token, locatie = self.token()
        self.locatie = locatie
        methode, pad, body = "POST", self.pad, None
        if naam in opdrachten:
            pad += "/command/" + naam
            body = p
        elif naam == "wake_up":
            pad += "/wake_up"
        elif naam == "vehicle_data":
            methode = "GET"
            pad += "/vehicle_data?endpoints=charge_state%3Bclimate_state%3Bdrive_state%3Bvehicle_state"
            if locatie and self.huis:
                pad += "%3Blocation_data"
        else:
            methode = "GET"

        self.tel(naam == "wake_up")
        code, inhoud = self.stuur(methode, pad, token, body)
        self.codes.append(str(code))
        if not 200 <= code < 300:
            raise Fout("Tesla geeft een HTTP-fout")
        antwoord = json.loads(inhoud)["response"]
        if body is not None and antwoord.get("result") is not True:
            raise Fout("Opdracht geweigerd door Tesla")
        return antwoord

    def lees(self):
        data = self.tesla("vehicle_data")
        l, k = data["charge_state"], data.get("climate_state") or {}
        accu, laden = l.get("battery_level"), l.get("charging_state")
        if type(accu) is not int or not 0 <= accu <= 100 or not isinstance(laden, str) or not laden:
            raise Fout("Accu of kabel onbekend")
        bereik, binnen = l.get("battery_range"), k.get("inside_temp")
        aan, grens = k.get("is_climate_on"), l.get("charge_limit_soc")
        self.meta["gelezen"] = time.time()
        self.bewaar(accu=accu, kabel=laden != "Disconnected", gezien=iso(time.time()), laadt=laden == "Charging",
                    grens=grens if type(grens) is int and 0 <= grens <= 100 else None,
                    bereik_km=round(bereik * 1.609344) if type(bereik) in (float, int) else None,
                    binnen_c=float(binnen) if type(binnen) in (float, int) else None,
                    klimaat=("aan" if aan else "uit") if type(aan) is bool else None)
        self.meta.update(binnen_tijd=time.time(), klimaat_tijd=time.time())
        if aan is False:
            self.bewaar(stop_mislukt=False)
        # thuis (ja), weg (nee) of onbekend (None). Zonder recht altijd onbekend; een uitlezing zonder
        # thuisadres (na een herstart) laat de laatste stand staan. Positie van de auto wordt niet bewaard.
        km = (data.get("vehicle_state") or {}).get("odometer")
        km = km if type(km) in (int, float) else None
        if not self.locatie:
            self.bewaar(thuis=None)
        elif self.huis:
            self.meta.update(thuis_tijd=time.time(), thuis_km=km)
            self.bewaar(thuis=thuis(self.huis, data.get("drive_state")))
        elif (self.s["thuis"] is True and km is not None and self.meta["thuis_km"] is not None
              and km - self.meta["thuis_km"] > 0.1):
            self.bewaar(thuis=None)  # gereden en geen thuisadres om mee te vergelijken
        return data

    def geen_zicht(self, reden):
        """We konden niet kijken. Slapen, niet online, overslaan of een mislukte lezing wissen de plek niet."""
        if reden == "wifi_weg":  # slapen en vertrekken zien er hetzelfde uit: straks nog eens kijken
            self.gemeld = time.time()
            self.meta.update(nakijk=time.time() + NAKIJK[0], nakijken=len(NAKIJK))
        elif reden == "km" or (reden is None and self.s["thuis"] is False):
            self.bewaar(thuis=None)  # aantoonbaar gereden, of aangekomen terwijl er nog "weg" stond

    def nakijken_klaar(self):
        if self.gemeld <= self.begin:
            self.meta["nakijk"] = 0

    def volgende_nakijk(self):
        with self.slot:
            # na een herstart is het thuisadres er nog niet (dat bewaren we niet): dan wachten tot HA het meegeeft
            if not self.huis or not self.meta["nakijk"] or time.time() < self.meta["nakijk"]:
                return None
            self.meta["nakijken"] -= 1
            self.meta["nakijk"] = time.time() + NAKIJK[1] if self.meta["nakijken"] > 0 else 0
            return ("ververs", {"reden": "nakijk"})

    def klaar(self, melding):
        """Einde van onze verwarmsessie, met of zonder opdracht."""
        self.meta.update(fouten=0, opnieuw=0, km=None)
        self.bewaar(stopt_om=None, stop_mislukt=False, stoel_bestuurder=0, stoel_bijrijder=0,
                    stuur=False, ontdooien=False)
        return melding

    def stop(self, slapend, zelf):
        """zelf=True is de automatische stop; die geldt alleen voor onze eigen, geparkeerde sessie."""
        if slapend:
            self.meta["klimaat_tijd"] = time.time()
            self.bewaar(klimaat="uit")
            return self.klaar("Auto slaapt, verwarming uit")
        data = self.lees()
        rijden, auto = data.get("drive_state"), data.get("vehicle_state")
        if (not isinstance(rijden, dict) or "shift_state" not in rijden
                or not isinstance(auto, dict) or type(auto.get("is_user_present")) is not bool):
            raise Fout("Onbekend of de auto geparkeerd staat")
        if rijden["shift_state"] not in (None, "P") or auto["is_user_present"]:
            return self.klaar("Niet uitgezet: er zit iemand in de auto")
        if zelf:
            km, nu = self.meta["km"], auto.get("odometer")
            if km is None or type(nu) not in (int, float) or nu - km > 0.1:  # Tesla telt in mijlen: ongeveer 160 m
                return self.klaar("Niet uitgezet: er is intussen gereden")
            warmte = [self.s[k] for k in (*SCHAKELAARS, "stoel_bestuurder", "stoel_bijrijder")]
            if self.s["klimaat"] == "uit" and not any(warmte):
                return self.klaar("Verwarming was al uit")
        # de hoofdstop eerst; een geweigerd onderdeel houdt de rest niet tegen
        delen = [("auto_conditioning_stop", {}, {})]
        delen += [(naam, {"on": False}, {k: False}) for k, naam in SCHAKELAARS.items() if self.s[k]]
        delen += [("remote_seat_heater_request", dict(seat_position=i, level=0), {"stoel_" + st: 0})
                  for i, st in enumerate(STOELEN) if self.s["stoel_" + st]]
        mislukt = None
        for naam, p, uit in delen:
            try:
                self.tesla(naam, **p)
                self.bewaar(**uit)
            except Fout as fout:
                mislukt = fout
        if mislukt:
            raise mislukt
        self.meta["klimaat_tijd"] = time.time()
        self.bewaar(klimaat="uit")
        return self.klaar("Verwarming uit")

    def actie(self, a, p):
        reden = p.get("reden") if a == "ververs" else None
        if a == "ververs":
            if "home_lat" in p:
                self.huis = (p["home_lat"], p["home_lon"])
            nu = time.time()
            # de nacontrole en de klok doen alleen iets als er iets na te kijken is
            if reden == "wifi_weg_na":
                if not self.meta["nakijk"]:
                    return self.s["melding"]
                reden = "nakijk"
            if reden == "klok" and nu - self.meta["gelezen"] < KLOK:
                return self.s["melding"]
            self.dagwissel()
            if any(self.s[k] >= n for k, n in LEESRUIMTE.items()):
                self.geen_zicht(reden)
                return "Uitlezen overgeslagen: bijna aan de kap"
            # een weggevallen wifi kan vertrek zijn: daar niet op wachten
            if reden not in ("wifi_weg", "nakijk") and nu - self.meta["poging"] < TUSSEN:
                self.geen_zicht(reden)
                return self.s["melding"]
            self.meta["poging"] = nu
            self.bewaar()
        aan = a == "klimaat_aan" or p.get("stand", 0) > 0 or p.get("aan", False)
        eind = self.s["stopt_om"]
        if a == "autostop":
            # zonder vastgelegde kilometerstand is het niet aantoonbaar onze sessie: nooit iets sturen
            te_lang = eind and time.time() > datetime.fromisoformat(eind).timestamp() + OPGEVEN
            if te_lang or self.meta["km"] is None:
                self.meta.update(fouten=0, opnieuw=0, km=None)
                self.bewaar(stopt_om=None, stop_mislukt=True)
                return MISLUKT
        staat = self.tesla()["state"]
        if self.stoppen:
            if staat not in ("online", "asleep"):
                raise Fout("Auto onbereikbaar")
            return self.stop(staat == "asleep", a == "autostop")
        if a == "ververs" and staat == "asleep":
            self.nakijken_klaar()  # een auto die wegrijdt slaapt niet
            if reden == "km":
                self.geen_zicht(reden)
        elif a == "ververs" and staat != "online":
            self.geen_zicht(reden)
        if staat == "asleep" and a == "ververs" and not self.s["stopt_om"]:
            # een slapende auto verwarmt niet: daarmee is een oude mislukte stop ook opgelost
            self.meta["klimaat_tijd"] = time.time()
            self.bewaar(klimaat="uit", stop_mislukt=False)
        if staat != "online":
            if not aan and a != "temperatuur":
                if a != "ververs":
                    return "Auto niet online"
                self.thuis_door_kabel()
                return "Slaapt" if staat == "asleep" or self.s["thuis"] is True else "Niet bereikbaar"
            self.tesla("wake_up")
            for _ in range(6):
                time.sleep(10)
                if self.tesla()["state"] == "online":
                    break
            else:
                raise Fout("auto niet wakker te krijgen")
        if aan or a == "ververs":
            data = self.lees()
            if a == "ververs":
                self.nakijken_klaar()
                versnelling = (data.get("drive_state") or {}).get("shift_state")
                if reden in ("wifi_weg", "nakijk") and self.s["thuis"] is True and versnelling in ("D", "R", "N"):
                    self.bewaar(thuis=None)  # nog bij huis maar aan het wegrijden
                    self.geen_zicht("wifi_weg")
                return "Bijgewerkt"
            if self.s["accu"] < 20 and not self.s["kabel"]:
                return f"Overgeslagen: accu {self.s['accu']}% en geen kabel"

        if aan:
            km = (data.get("vehicle_state") or {}).get("odometer")
            if type(km) not in (int, float):
                raise Fout("Kilometerstand onbekend, niet aangezet")
            self.meta.update(fouten=0, opnieuw=0, km=km, klimaat_tijd=time.time())
            self.bewaar(stopt_om=iso(time.time() + 1800), stop_mislukt=False)
        if a in ("temperatuur", "klimaat_aan"):
            t = p.get("graden", self.s["doel_c"])
            self.tesla("set_temps", driver_temp=t, passenger_temp=t)
            if a == "temperatuur":
                self.bewaar(doel_c=t)
                return "Temperatuur ingesteld"
            self.tesla("auto_conditioning_start")
            wijzig = dict(klimaat="aan")
        elif a == "stoel":
            self.tesla("remote_seat_heater_request", seat_position=STOELEN.index(p["stoel"]),
                       level=p["stand"])
            wijzig = {"stoel_" + p["stoel"]: p["stand"]}
        else:
            self.tesla(SCHAKELAARS[a], on=p["aan"])
            wijzig = {a: p["aan"]}
        if wijzig.get("klimaat"):
            self.meta["klimaat_tijd"] = time.time()
        self.bewaar(**wijzig)
        return "Uitgevoerd"

    def voer_uit(self, a, p):
        self.stoppen, self.codes = a in STOP, []
        self.begin = time.time()
        try:
            melding = self.actie(a, p)
            resultaat = "klaar"
        except Exception as fout:
            resultaat = "mislukt"
            melding = str(fout) if isinstance(fout, Fout) else "Uitvoeren mislukt"
            if a == "ververs":
                self.geen_zicht(p.get("reden"))
            if a in STOP:
                self.s["stop_mislukt"] = True  # meteen zichtbaar, niet pas na de laatste poging
                if a == "autostop":
                    self.meta["fouten"] += 1
                    # eerst elke minuut, daarna elke tien minuten, tot de harde eindtijd
                    self.meta["opnieuw"] = time.time() + (60 if self.meta["fouten"] <= 5 else 600)
        logging.info("%s %s %s", " ".join(filter(None, (a, p.get("reden")))), resultaat, " ".join(self.codes))
        self.bewaar(melding=melding)

    def plan(self, a, p):
        with self.slot:
            if not self.taak and a != "klimaat_uit" and self.nodig():
                self.taak = ("autostop", {})
                self.slot.notify()
            if self.taak:
                if a != "klimaat_uit":
                    if a == "ververs":
                        self.geen_zicht(p.get("reden"))  # overgeslagen: een vertrek mag niet verloren gaan
                    return False
                self.stop_wacht = True
            else:
                self.taak = (a, p)
                self.slot.notify()
            return True

    def nodig(self):
        eind = self.s["stopt_om"]
        return (eind and time.time() >= self.meta["opnieuw"]
                and time.time() >= datetime.fromisoformat(eind).timestamp())

    def werk(self):
        while True:
            with self.slot:
                while not self.taak:
                    if self.nodig():
                        self.taak = ("autostop", {})
                        break
                    self.taak = self.volgende_nakijk()
                    if self.taak:
                        break
                    self.slot.wait(20)
            try:
                self.voer_uit(*self.taak)
            except OSError:
                self.s["melding"] = "Opslaan mislukt"
            with self.slot:
                self.taak = ("klimaat_uit", {}) if self.stop_wacht else None
                self.stop_wacht = False


class Verzoek(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def antwoord(self, code, tekst):
        self.send_response(code)
        self.send_header("Content-Type", ("application/json" if isinstance(tekst, dict)
                                          else "text/plain; charset=utf-8"))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write((json.dumps(tekst) if isinstance(tekst, dict) else tekst).encode())

    def behandel(self):
        get = self.command == "GET"
        if get and self.path == "/healthz":
            return self.antwoord(200, "ok")
        auth = self.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(auth, self.server.auth):
            return self.antwoord(401, "Geen toegang")
        dienst = self.server.dienst
        if get and self.path == "/status":
            return self.antwoord(200, dienst.status())
        a = self.path.removeprefix("/")
        if self.command != "POST" or a not in ACTIES or self.path != "/" + a:
            return self.antwoord(404, "Onbekend pad")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 <= n <= 1024 or "Transfer-Encoding" in self.headers:
                raise ValueError
            p = json.loads(self.rfile.read(n)) if n else {}
            if not geldig(a, p):
                raise ValueError
        except (ValueError, RecursionError):
            return self.antwoord(400, "Ongeldige invoer")
        if not dienst.plan(a, p):
            if a == "ververs":
                # geen fout: Home Assistant zou het verzoek met het thuisadres in zijn log zetten
                return self.antwoord(202, "bezig, overgeslagen")
            return self.antwoord(409, "bezig")
        self.antwoord(202, "Geaccepteerd")

    def __getattr__(self, naam):
        if naam.startswith("do_"):
            return self.behandel
        raise AttributeError(naam)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sleutel = Path(os.getenv("KEY_FILE", "/key/key")).read_text().strip()
    vin = Path(os.getenv("VIN_FILE", "/vin/vin")).read_text().strip()
    if not sleutel or not vin:
        raise SystemExit("Configuratie ontbreekt")
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8787"))), Verzoek)
    server.auth = ("Bearer " + sleutel).encode()
    server.dienst = Dienst(os.getenv("STATE_FILE", "/state/state.json"), vin)
    threading.Thread(target=server.dienst.werk, daemon=True).start()
    server.serve_forever()
