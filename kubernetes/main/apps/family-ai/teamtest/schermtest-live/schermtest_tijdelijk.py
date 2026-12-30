#!/usr/bin/env python3
"""Live schermtest voor Open WebUI 0.11.4 met tijdelijke accounts.

Het mailadres bevat een willekeurige nonce en een eigendomsmerk dat we
met het beheerderswachtwoord berekenen. Het willekeurige accountwachtwoord
staat daar los van en blijft alleen in het geheugen. Zonder geldig merk
of geldige aanmaaktijd blijven accounts ongemoeid. Na SIGKILL kan een
volgende Job het wachtwoord van een achterblijver ouder dan 11400 seconden
opnieuw instellen. Accounts van de huidige Job ruimen we direct op, ook bij
afgebroken aanmaak. Alleen vaste codes in de log, nooit foutteksten.
"""
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAP = Path(__file__).resolve().parent
PREFIX = "schermtest-tijdelijk-"
PBKDF2_ITERATIES = 600_000
RESTLEEFTIJD = 11400  # activeDeadlineSeconds 10800 plus tien minuten marge
GROEPEN = {"volwassen": "owui-profiel-test", "kind": "owui-profiel-test-kind"}
PADEN = (
    ("automations/list", "automations/{}/delete"),
    ("chats/all", "chats/{}"),
    ("notes/", "notes/{}/delete"),
    ("knowledge/", "knowledge/{}/delete"),
    ("files/?content=false", "files/{}"),
    ("memories/", "memories/{}"),
)
KLASSE = {"werkt": "pass", "werkt niet": "fail", "bestaat niet": "skip", "niet gemeten": "skip"}
REDENEN = ("geen_antwoord", "niet_klaar", "geen_voortgang", "kort", "mist", "geen_link", "herhaallus", "weigert", "vragen", "verboden", "overig")
ANTWOORDSOORTEN = ("niet_gezocht", "zoeken_stuk", "niets_gevonden", "link_weg", "bestand_niet_gezien",
                   "andere_vorm", "onbekend", "mist_eerste")
GEVALLEN = {str(i) for i in range(1, 19)} | {"A1", "F2", "F2b", "F3", "H1"}
GEVALLEN.update(f"S{i}" for i in range(1, 22))
GEVALLEN.update(f"M{i}" for i in range(1, 10))


def meld(code, klasse, status):
    print(json.dumps({"probe_run": {"result": code, "class": klasse}, "probe_exit": status}), flush=True)


def http(url):
    def vraag(pad, token=None, data=None, method=None):
        req = urllib.request.Request(url + "/api/v1/" + pad, method=method,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={"Content-Type": "application/json"})
        if token:
            req.add_unredirected_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(req, timeout=15) as antwoord:
            if pad == "chats/all":  # 0.11.4: NDJSON, ook vastgezette en gearchiveerde chats
                return [json.loads(regel) for regel in antwoord if regel.strip()]
            return json.load(antwoord)
    return vraag


def paginas(api, pad, token, sleutel="items"):
    rijen = []
    pagina = 1
    gezien = set()
    while True:
        resultaat = api(pad + ("&" if "?" in pad else "?") + f"page={pagina}", token)
        deel = resultaat[sleutel]
        if not isinstance(deel, list):
            raise ValueError
        for rij in deel:
            nummer = identificatie(rij)
            if nummer in gezien:
                raise ValueError
            gezien.add(nummer)
        rijen.extend(deel)
        if len(rijen) == resultaat["total"]:
            return rijen
        if not deel or len(rijen) > resultaat["total"]:
            raise ValueError
        pagina += 1


def eigendomsmerk(nonce):
    return hashlib.pbkdf2_hmac(
        "sha256", os.environ["WEBUI_ADMIN_PASSWORD"].encode(),
        b"schermtest-eigenaar:" + nonce.encode("ascii"), PBKDF2_ITERATIES,
    ).hex()[:24]


def geldig_merk(mail):
    match = re.fullmatch(re.escape(PREFIX) + r"([0-9a-f]{16})([0-9a-f]{24})@example\.invalid", mail)
    return match is not None and hmac.compare_digest(match[2], eigendomsmerk(match[1]))


def vind(api, admin):
    return [u for u in paginas(api, "users/?query=" + PREFIX, admin, "users")
            if u["role"] == "user" and geldig_merk(u["email"])]


def identificatie(rij):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", rij["id"]):
        raise ValueError
    return rij["id"]


def nieuw_wachtwoord():
    return "Aa1!" + secrets.token_urlsafe(32)


def sessie(api, gebruiker, wachtwoord):
    login = api("auths/signin", data={"email": gebruiker["email"], "password": wachtwoord})
    if (login["id"] != identificatie(gebruiker) or login["email"] != gebruiker["email"]
            or login["role"] != "user" or not login["token"]):
        raise ValueError
    return login["token"]


def eigen(api, token, uid, pad):
    try:
        if pad in ("notes/", "memories/", "chats/all"):
            rijen = api(pad, token)
        else:
            rijen = paginas(api, pad, token)
    except urllib.error.HTTPError as fout:
        if pad in ("automations/list", "memories/") and fout.code in (403, 404):
            fout.close()
            return  # Optionele functie niet beschikbaar voor dit account.
        raise
    if not isinstance(rijen, list):
        raise ValueError
    for rij in rijen:
        # NoteItemResponse bevat alleen user.id. Andere lijsten geven user_id.
        eigenaar = rij["user"]["id"] if pad == "notes/" and "user_id" not in rij else rij["user_id"]
        if not isinstance(eigenaar, str) or not eigenaar:
            raise ValueError
        if eigenaar == uid:
            yield identificatie(rij)


def opruimfout(n, stap, fout):
    klasse = fout if isinstance(fout, str) else type(fout).__name__
    if klasse not in ("Rest", "Refused", "HTTPError", "URLError", "TimeoutError", "ValueError", "RuntimeError"):
        klasse = "Exception"
    meld(f"opruim_a{n}_{stap}", klasse, fout.code if isinstance(fout, urllib.error.HTTPError) else 0)


def ruim_account_op(api, admin, gebruiker, n, wachtwoord):
    try:
        uid = identificatie(gebruiker)
        token = sessie(api, gebruiker, wachtwoord)
    except Exception as fout:
        opruimfout(n, "signin", fout)
        return False

    gelukt = True
    for pad, weg in PADEN:
        try:
            for nummer in eigen(api, token, uid, pad):
                api(weg.format(nummer), token, method="DELETE")
        except Exception as fout:
            opruimfout(n, pad.split("/")[0], fout)
            gelukt = False
    for pad, _ in PADEN:
        stap = pad.split("/")[0]
        try:
            if any(eigen(api, token, uid, pad)):
                opruimfout(n, "left_" + stap, "Rest")
                gelukt = False
        except Exception as fout:
            opruimfout(n, "check_" + stap, fout)
            gelukt = False
    if not gelukt:
        return False
    try:
        if api("users/" + uid, admin, method="DELETE") is True:
            return True
        opruimfout(n, "user_delete", "Refused")
    except Exception as fout:
        opruimfout(n, "user_delete", fout)
    return False


def opruimen(api, admin, wachtwoorden):
    # Zonder accountnummer gebruiken we a1 voor fouten bij het ophalen van de lijst.
    try:
        gebruikers = vind(api, admin)
    except Exception as fout:
        opruimfout(1, "list_accounts", fout)
        return False

    schoon = True
    grens = int(time.time()) - RESTLEEFTIJD
    nummers = {}
    for n, gebruiker in enumerate(gebruikers, 1):
        wachtwoord = wachtwoorden.get(gebruiker["email"])
        aangemaakt = gebruiker.get("created_at")
        if type(aangemaakt) is not int or (wachtwoord is None and aangemaakt >= grens):
            meld("opruim_overgeslagen", "skip", 0)
            if wachtwoord is not None:
                schoon = False
            continue
        uid = gebruiker["id"]  # Al gecontroleerd door paginas.
        nummers[uid] = n
        for poging in range(3):
            if poging:
                time.sleep(0.2)
            if wachtwoord is None:
                # 0.11.4 UserUpdateForm laat alle weggelaten velden ongemoeid.
                nieuw = nieuw_wachtwoord()
                try:
                    api(f"users/{uid}/update", admin, {"password": nieuw}, method="POST")
                except Exception as fout:
                    opruimfout(n, "reset", fout)
                    continue
                wachtwoord = nieuw
            if ruim_account_op(api, admin, gebruiker, n, wachtwoord):
                break
        else:
            schoon = False
    if not schoon:
        return False
    try:
        rest = [u for u in vind(api, admin) if u["id"] in nummers]
    except Exception as fout:
        opruimfout(1, "list_accounts", fout)
        return False
    for u in rest:
        opruimfout(nummers[u["id"]], "list_accounts", "Rest")
    return not rest


def maak(api, admin, wachtwoorden):
    groepen = {g["name"]: identificatie(g) for g in api("groups/", admin)}
    accounts = {}
    for soort, naam in GROEPEN.items():
        nonce = secrets.token_hex(8)
        mail = PREFIX + nonce + eigendomsmerk(nonce) + "@example.invalid"
        wachtwoorden[mail] = nieuw_wachtwoord()  # Ook bij een verloren antwoord kunnen we opruimen.
        u = api("auths/add", admin, dict(email=mail, password=wachtwoorden[mail], name="Schermtest", role="user"))
        if u["email"] != mail or u["role"] != "user":
            raise ValueError
        if not api(f"groups/id/{groepen[naam]}/users/add", admin, {"user_ids": [identificatie(u)]}):
            raise ValueError
        accounts[soort] = {"token": sessie(api, u, wachtwoorden[mail])}
    return accounts


@contextmanager
def browser_url(url):
    # Chromium staat het klembord toe op loopback.
    poort = os.environ.get("SCHERMTEST_LOKALE_POORT")
    if not poort:
        yield url
        return
    doel = urllib.parse.urlsplit(url)
    adres = (doel.hostname, doel.port or 80)

    class Verbinding(socketserver.BaseRequestHandler):
        def handle(self):
            with socket.create_connection(adres) as webui:
                richtingen = {self.request: webui, webui: self.request}
                while richtingen:
                    for bron in select.select(list(richtingen), [], [])[0]:
                        data = bron.recv(65536)
                        if data:
                            richtingen[bron].sendall(data)
                        else:
                            richtingen.pop(bron).shutdown(socket.SHUT_WR)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

        def handle_error(self, request, client_address):
            pass  # Geen foutteksten naar stderr.

    with Server(("127.0.0.1", int(poort)), Verbinding) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()


def meet(url, accounts, extra):
    with tempfile.TemporaryDirectory() as tmp, \
            tempfile.TemporaryDirectory(dir=os.environ.get("SCHERMTEST_PRIVE")) as prive, browser_url(url) as live:
        bestand = Path(prive) / "sessies.json"
        with os.fdopen(os.open(bestand, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            json.dump(accounts, f)
        # Vaste opties achteraan zodat ook verkorte argparse-opties ze niet overschrijven.
        cmd = [sys.executable, str(MAP / "schermtest.py"), *extra, "--live", live, "--accounts", str(bestand),
               "--uit", tmp, "--taken", str(MAP / "schermtest-taken.json")]
        env = {k: v for k, v in os.environ.items() if not k.startswith("WEBUI_ADMIN_")}
        status = subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        rijen = json.loads((Path(tmp) / "resultaten.json").read_text())
        if not isinstance(rijen, list) or not rijen:
            raise ValueError
        fout = False
        for rij in rijen:
            code = str(rij.get("geval"))
            klasse = KLASSE.get(rij.get("uitkomst"), "invalid")
            if code not in GEVALLEN:
                code, klasse = "unknown", "invalid"
            else:
                profiel = rij["profiel"] if rij["profiel"] in GROEPEN else "unknown"
                breedte = rij["breedte"] if rij["breedte"] in ("laptop", "telefoon") else "_"
                code = f"g{code}_{profiel}_{breedte}"
            meld(code, klasse, status)
            if klasse == "fail":
                reden, lengte = rij.get("reden"), rij.get("lengte")
                meld(("why_" + code)[:40], reden if reden in REDENEN else "overig", lengte if type(lengte) is int else 0)
                soort = rij.get("antwoordsoort")
                if reden in ("mist", "geen_link") and soort in ANTWOORDSOORTEN:
                    meld(("kind_" + code)[:40], soort, 0)
            fout |= klasse in ("invalid", "fail")
        return status or int(fout)


def main(extra, api=None):
    status, schoon, admin = 2, False, None
    wachtwoorden = {}

    def stop(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise KeyboardInterrupt

    oud = signal.signal(signal.SIGTERM, stop)
    try:
        url = os.environ["OWUI_URL"].rstrip("/")
        api = api or http(url)
        login = api("auths/signin", data={"email": os.environ["WEBUI_ADMIN_EMAIL"],
                                         "password": os.environ["WEBUI_ADMIN_PASSWORD"]})
        if login["role"] != "admin" or not login["token"]:
            raise ValueError
        admin = login["token"]
        if opruimen(api, admin, wachtwoorden):
            status = meet(url, maak(api, admin, wachtwoorden), extra)
    except (Exception, KeyboardInterrupt):
        meld("runner", "invalid", status)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            schoon = bool(admin) and opruimen(api, admin, wachtwoorden)
        except Exception:
            schoon = False
        signal.signal(signal.SIGTERM, oud)
        meld("cleanup", "pass" if schoon else "open", 0 if schoon else 1)
    return status or int(not schoon)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
