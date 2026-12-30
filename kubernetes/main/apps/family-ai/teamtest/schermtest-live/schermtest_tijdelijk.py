#!/usr/bin/env python3
"""Live schermtest voor Open WebUI 0.11.4. Draai maar één Job tegelijk.

Een volgende Job met hetzelfde beheerderswachtwoord ruimt ook na SIGKILL op.
Geen foutteksten naar de log: ook een exception kan sessiegegevens bevatten.
"""
from contextlib import contextmanager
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


def vind(api, admin):
    return [u for u in paginas(api, "users/?query=" + PREFIX, admin, "users")
            if re.fullmatch(PREFIX + r"[^@\s]+@example\.invalid", u["email"]) and u["role"] == "user"]


def identificatie(rij):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", rij["id"]):
        raise ValueError
    return rij["id"]


def gegevens(mail):
    # Willekeurige nonce in het adres. Zo kan ook de volgende Job als deze
    # gebruiker inloggen zonder opgeslagen wachtwoord of beheerder-reset.
    sleutel = os.environ["WEBUI_ADMIN_PASSWORD"].encode()
    return {"email": mail, "password": "Aa1!" + hmac.digest(sleutel, mail.encode(), "sha256").hex()}


def sessie(api, gebruiker):
    login = api("auths/signin", data=gegevens(gebruiker["email"]))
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
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", klasse):
        klasse = "Exception"
    meld(f"opruim_a{n}_{stap}", klasse, fout.code if isinstance(fout, urllib.error.HTTPError) else 0)


def ruim_account_op(api, admin, gebruiker, n):
    try:
        uid = identificatie(gebruiker)
        token = sessie(api, gebruiker)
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


def opruimen(api, admin):
    # Zonder accountnummer gebruiken we a1 voor fouten bij het ophalen van de lijst.
    try:
        gebruikers = vind(api, admin)
    except Exception as fout:
        opruimfout(1, "list_accounts", fout)
        return False

    schoon = True
    for n, gebruiker in enumerate(gebruikers, 1):
        for poging in range(3):
            if poging:
                time.sleep(0.2)
            if ruim_account_op(api, admin, gebruiker, n):
                break
        else:
            schoon = False
    if not schoon:
        return False
    try:
        rest = vind(api, admin)
    except Exception as fout:
        opruimfout(1, "list_accounts", fout)
        return False
    nummers = {u["id"]: n for n, u in enumerate(gebruikers, 1)}
    for u in rest:
        opruimfout(nummers.get(u["id"], 1), "list_accounts", "Rest")
    return not rest


def maak(api, admin):
    groepen = {g["name"]: identificatie(g) for g in api("groups/", admin)}
    accounts = {}
    for soort, naam in GROEPEN.items():
        mail = PREFIX + secrets.token_hex(16) + "@example.invalid"
        u = api("auths/add", admin, dict(gegevens(mail), name="Schermtest", role="user"))
        if u["email"] != mail or u["role"] != "user":
            raise ValueError
        if not api(f"groups/id/{groepen[naam]}/users/add", admin, {"user_ids": [identificatie(u)]}):
            raise ValueError
        accounts[soort] = {"token": sessie(api, u)}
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
                code = f"g{code}_{rij['profiel']}_{rij['breedte']}"
                code = re.sub(r"[^A-Za-z0-9_]", "_", code[:40])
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
        if opruimen(api, admin):
            status = meet(url, maak(api, admin), extra)
    except (Exception, KeyboardInterrupt):
        meld("runner", "invalid", status)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            schoon = bool(admin) and opruimen(api, admin)
        except Exception:
            schoon = False
        signal.signal(signal.SIGTERM, oud)
        meld("cleanup", "pass" if schoon else "open", 0 if schoon else 1)
    return status or int(not schoon)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
