#!/usr/bin/env python3
"""Schermtest van de gezinschat: een headless browser bedient Open WebUI zoals een mens (typen, bijlage kiezen, op de
knop drukken, het gedownloade bestand openen) en meet wat er op het GETOONDE scherm staat. Kaart tsk-2026-11-28-202.

De kernregel: een gebruiksgeval "werkt" alleen als het op het scherm gemeten is met een echt modelantwoord (een lopende
stroom door de echte Open WebUI), met schermafdruk als bewijs. Nooit de opgeslagen tekst of een verzonnen antwoord toetsen.

  lokaal (namaakmodel, echte Open WebUI 0.11.4):   eval/schermtest.py --lokaal <owui-venv-dir> --uit <map>
  live (echt model, vaste testaccounts):           eval/schermtest.py --live <url> --accounts <json-bestand-mode-600> --uit <map>

Accountbestand voor --live: {"volwassen": ["e-mail", "wachtwoord"], "kind": [...], "ander": [...]} (alleen de testprofielen,
nooit een echt gezinslid). Wachtwoorden verlaten het proces niet en komen nooit in uitvoer of schermafdrukken van het
inlogformulier (dat wordt niet gefotografeerd met ingevuld wachtwoord).

Uitvoer: <uit>/resultaten.json en resultaten.md (een regel per geval, profielsoort en breedte: werkt, werkt niet,
bestaat niet, niet gemeten; met meetwaarden en pad van de schermafdruk). Exit 1 bij een "werkt niet".
Playwright-venv op de Mini: ~/.team-work/schermtest-venv/v (python-docx, pypdf, pillow, reportlab, openpyxl, python-pptx).
"""
import argparse
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
BROWSER = Path.home() / "Library/Caches/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-mac-arm64/chrome-headless-shell"
BREEDTES = {"laptop": dict(viewport={"width": 1280, "height": 800}),
            "telefoon": dict(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)}
TIJD_EERSTE_TEKEN = 20.0     # s: boven deze grens is het een fout (alleen live; lokaal zeer snel)
TIJD_KLAAR = 120.0
RESULT = []
AUTOMATIONS = False   # --automations: het scherm van herinneringen en terugkerende taken (alleen volwassen profiel)
KAN = None       # sleutels die aan staan (--kan); None = nu_aan uit content/kunnen.json
LOKAAL = False
KODES = {"a": "KODE-ZEBRA4711", "b": "KODE-OTTER2026", "c": "KODE-MAAN8842", "d": "5599",
         "t": "KODE-TABEL3141", "n": "KODE-NOTITIE2718", "x": "KODE-TWEEDEBLAD1618"}


def tegel_titels(soort, kan):
    """Titles of the start tiles this kind must show (all keys of the example on) and of the other kind's own tiles."""
    c = HERE.parent / "content"
    k = json.loads((c / "kunnen.json").read_text(encoding="utf-8"))
    aan = set(kan) if kan else set(k["nu_aan"])
    sets = json.loads((c / "startsuggesties.json").read_text(encoding="utf-8"))
    eigen = "kind" if soort == "kind" else "volwassen"
    ander = "volwassen" if eigen == "kind" else "kind"
    hier = [v["titel"] for v in sets[eigen] if set(v["vereist"]) <= aan]
    elders = [v["titel"] for v in sets[ander] if set(v["vereist"]) <= aan and v["titel"] not in hier]
    zonder = [v["titel"] for v in sets[eigen] if not set(v["vereist"]) <= aan and v["titel"] not in hier]
    return hier, elders + zonder


def noteer(geval, soort, breedte, stap, uitkomst, meting="", bewijs="", detail="", reden="", lengte=0, antwoordsoort=""):
    rij = dict(geval=geval, profiel=soort, breedte=breedte, stap=stap, uitkomst=uitkomst, meting=meting,
               bewijs=str(bewijs), detail=str(detail)[:300], reden=reden, lengte=lengte)
    if antwoordsoort and uitkomst == "werkt niet" and reden in ("mist", "geen_link"):
        rij["antwoordsoort"] = antwoordsoort
    RESULT.append(rij)
    print(f"{uitkomst.upper():13} {geval:>3} {soort:9} {breedte:8} {stap} {meting} {detail if uitkomst != 'werkt' else ''}"[:220], flush=True)


# ---------------------------------------------------------------- testbestanden (verzonnen inhoud)
def maak_brief(pad):
    tekst = f"Brief van de gemeente. Referentie {KODES['c']}."
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
    except ImportError:
        # Eén pagina met vaste ASCII-tekst. Bereken alle offsets in bytes.
        inhoud = f"BT /F1 12 Tf 72 760 Td ({tekst}) Tj ET".encode("ascii")
        objecten = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(inhoud), inhoud),
        ]
        pdf = bytearray(b"%PDF-1.4\n")
        xref = [b"0000000000 65535 f \n"]
        for nummer, obj in enumerate(objecten, 1):
            xref.append(b"%010d 00000 n \n" % len(pdf))
            pdf.extend(b"%d 0 obj\n%s\nendobj\n" % (nummer, obj))
        start = len(pdf)
        pdf.extend(b"xref\n0 %d\n" % len(xref) + b"".join(xref))
        pdf.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(xref), start))
        pad.write_bytes(pdf)
    else:
        c = canvas.Canvas(str(pad), pagesize=A4)
        c.drawString(72, 760, tekst)
        c.save()


def maak_bestanden(d: Path):
    d.mkdir(parents=True, exist_ok=True)
    import docx
    from PIL import Image, ImageDraw, ImageFont
    import openpyxl
    from pptx import Presentation
    f = {}
    doc = docx.Document()
    doc.add_heading("Verslag buurtfeest", 1)
    doc.add_paragraph(f"De geheime code van dit verslag is {KODES['a']}. Gemaakt met é, ë en €.")
    doc.save(d / "verslag.docx"); f["docx"] = d / "verslag.docx"
    doc = docx.Document()
    doc.add_heading("Notitie tuinploeg", 1)
    doc.add_paragraph(f"De code van deze notitie is {KODES['b']}.")
    doc.save(d / "notitie.docx"); f["docx2"] = d / "notitie.docx"
    f["pdf"] = d / "brief.pdf"
    maak_brief(f["pdf"])
    im = Image.new("RGB", (900, 300), "white")
    # an exercise a child would photograph: the local vision model called a bare code label "sensitive" (measured 24-12, tsk-2026-11-28-202)
    ImageDraw.Draw(im).text((30, 120), f"OPGAVE 7: bereken {KODES['d']} + 1210", fill="black", font=ImageFont.load_default(40))
    im.save(d / "opgave.png"); f["foto"] = d / "opgave.png"
    wb = openpyxl.Workbook(); wb.active.append(["code", KODES["a"]]); wb.save(d / "cijfers.xlsx"); f["xlsx"] = d / "cijfers.xlsx"
    p = Presentation(); s = p.slides.add_slide(p.slide_layouts[1]); s.shapes.title.text = "Dia"
    s.placeholders[1].text = KODES["b"]; p.save(d / "dia.pptx"); f["pptx"] = d / "dia.pptx"
    # rijkere kantoorbestanden (tsk-2026-11-28-204): een tabel in Excel op een tweede blad zonder kopregel, en in PowerPoint een tabel en spreekt-notities
    wb = openpyxl.Workbook(); wb.active.title = "Cijfers"; wb.active.append(["naam", "waarde"]); wb.active.append(["rij", KODES["t"]])
    w2 = wb.create_sheet("Tweede"); w2.append([KODES["x"]]); wb.save(d / "rijk.xlsx"); f["xlsx_rijk"] = d / "rijk.xlsx"
    from pptx.util import Inches
    p = Presentation(); s = p.slides.add_slide(p.slide_layouts[5]); s.shapes.title.text = "Planning"
    tb = s.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table
    for r, rij in enumerate([["maand", "code"], ["jan", KODES["t"]]]):
        for c, v in enumerate(rij):
            tb.cell(r, c).text = v
    s.notes_slide.notes_text_frame.text = "Spreeknotitie " + KODES["n"]; p.save(d / "rijk.pptx"); f["pptx_rijk"] = d / "rijk.pptx"
    # een iPhone-foto (HEIC, met EXIF-locatie) en een foto zonder tekst: alleen met een echt model op de bijlagenlaag zinvol (live)
    try:
        import subprocess
        im = Image.new("RGB", (800, 600), (180, 210, 240)); ImageDraw.Draw(im).ellipse((100, 100, 500, 500), fill=(40, 160, 60))
        ex = Image.Exif(); ex[0x8825] = {1: "N", 2: (52.0, 22.0, 0.0), 3: "E", 4: (4.0, 53.0, 0.0)}
        im.save(d / "zonder-tekst.jpg", exif=ex); f["foto_leeg"] = d / "zonder-tekst.jpg"
        subprocess.run(["/usr/bin/sips", "-s", "format", "heic", str(d / "zonder-tekst.jpg"), "--out", str(d / "iphone.heic")], check=True, capture_output=True)
        f["heic"] = d / "iphone.heic"
    except Exception:
        pass
    return f


# ---------------------------------------------------------------- het scherm
def start_browser(pw):
    if url := os.environ.get("SCHERMTEST_CDP"):
        return pw.chromium.connect_over_cdp(url)
    if BROWSER.exists():
        return pw.chromium.launch(executable_path=str(BROWSER))
    return pw.chromium.launch()


class Scherm:
    def __init__(self, pw, url, soort, breedte, uit, account, modelnaam=None):
        self.url, self.soort, self.breedte, self.uit, self.account = url.rstrip("/"), soort, breedte, uit, account
        self.browser = start_browser(pw)
        self.ctx = self.browser.new_context(locale="nl-NL", accept_downloads=True, **BREEDTES[breedte])
        self.ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.url)
        self.pg = self.ctx.new_page()
        self.pg.set_default_timeout(15000)
        (uit / breedte).mkdir(parents=True, exist_ok=True)
        self.n = 0

    def foto(self, geval, stap):
        self.n += 1
        p = self.uit / self.breedte / f"{self.soort}-g{geval}-{self.n:02d}-{stap}.png"
        masker = [self.pg.locator(".user-message, #chat-input, #response-content-container, .status-description")] if geval == 2 else []
        self.pg.screenshot(path=str(p), full_page=False, mask=masker)
        return p.relative_to(self.uit.parent) if self.uit.parent in p.parents else p

    def inloggen(self):
        pg = self.pg
        if isinstance(self.account, dict):   # aangeleverde sessie (Atlas): geen wachtwoord
            self.ctx.add_cookies([{"name": "token", "value": self.account["token"], "url": self.url}])
            pg.goto(self.url + "/")
            pg.wait_for_selector("#chat-input", timeout=30000)
            pg.evaluate("t => localStorage.setItem('token', t)", self.account["token"])
            self.sluit_popups()
            return
        pg.goto(self.url + "/auth")   # the 0.14 login field is type=text id=email, 0.11 type=email
        pg.fill("input#email, input[type=email]", self.account[0]); pg.fill("input[type=password]", self.account[1])
        pg.click("button[type=submit]")
        pg.wait_for_selector("#chat-input", timeout=30000)
        self.sluit_popups()

    def sluit_popups(self):
        for _ in range(3):
            for naam in ("Okay, Let's Go!", "Okay", "Close", "Sluiten"):
                b = self.pg.locator(f"button:has-text('{naam}')").first
                try:
                    if b.is_visible(timeout=300):
                        b.click(); self.pg.wait_for_timeout(300)
                except Exception:
                    pass

    def nieuw(self):
        self.pg.goto(self.url + "/")
        self.pg.wait_for_selector("#chat-input")
        self.sluit_popups()

    def laatste(self):
        return self.pg.locator("#response-content-container").last

    def aantal_antwoorden(self):
        return self.pg.locator("#response-content-container").count()

    def vraag(self, tekst, wacht=TIJD_KLAAR, bijlagen=()):
        """Typ, (bijlagen kiezen), verstuur; meet tijd tot eerste teken en tot klaar. Geeft (tekst, t_eerste, t_klaar)."""
        pg = self.pg
        n0 = self.aantal_antwoorden()
        if bijlagen:
            self.bijlage(bijlagen)
        pg.click("#chat-input")
        typ(pg, tekst)
        t0 = time.time()
        if self.breedte == "telefoon":     # op een aanraakscherm is Enter een nieuwe regel: de verzendknop gebruiken, zoals een mens
            pg.locator("#send-message-button").tap()
        else:
            pg.keyboard.press("Enter")
        t_eerste = None
        while time.time() - t0 < wacht:
            if self.aantal_antwoorden() > n0:
                tx = self.laatste().inner_text().strip()
                if tx and t_eerste is None:
                    t_eerste = time.time() - t0
                if self.klaar():
                    return self.laatste().inner_text(), (t_eerste if t_eerste is not None else time.time() - t0), time.time() - t0
            pg.wait_for_timeout(150)
        return (self.laatste().inner_text() if self.aantal_antwoorden() > n0 else ""), t_eerste, None

    def klaar(self):
        return self.pg.locator("button[aria-label='Regenereren'], button[aria-label='Regenerate']").last.is_visible() and not self.pg.locator("button[aria-label='Stop'], button[aria-label='Stoppen']").count()

    def bijlage(self, paden):
        inp = self.pg.locator("input[type=file]:not(#camera-input)").first
        inp.set_input_files([str(p) for p in paden])
        # wacht tot de uploads klaar zijn (geen voortgangsbalk meer)
        t0 = time.time()
        self.pg.wait_for_timeout(1500)
        while time.time() - t0 < 60:
            if not self.pg.locator("[aria-label='Uploading'], .animate-spin").count():
                break
            self.pg.wait_for_timeout(300)

    def uitloggen(self):
        self.pg.goto(self.url + "/")
        self.pg.wait_for_selector("#chat-input")
        if self.breedte == "telefoon":     # op de telefoon staat de zijbalk dicht: eerst openen, zoals een mens
            self.pg.locator("button[aria-label='Zijbalk openen'], button[aria-label='Open Sidebar']").first.tap()
            self.pg.wait_for_timeout(500)
        self.pg.locator("button[aria-label='Gebruikersmenu']:visible, button[aria-label='User menu']:visible").first.click()
        self.pg.locator("text=/Sign Out|Uitloggen|Afmelden/i").first.click()
        self.pg.wait_for_url(re.compile(r"/auth"), timeout=15000)

    def sluit(self):
        self.browser.close()


def ontbreekt(verwacht, tekst):
    """De verwachte woorden die niet in de tekst staan; hoofdletters tellen niet (22-12: "Tandarts" werd als gemist geteld)."""
    return [c for c in verwacht if c.casefold() not in tekst.casefold()]


def weigert_bestand(tekst, soort):
    """Zegt een zin dat dit bestand niet gemaakt kan worden? soort is "excel" of "powerpoint" ("" = niet toetsen). Per zin, zodat
    "je hoeft niets te typen: druk op de Excel-knop" geen weigering is."""
    if not soort:
        return False
    wat = {"excel": r"(?:excel|\.?xlsx)", "powerpoint": r"(?:power\s?point|\.?pptx)"}[soort]
    ding = rf"(?:{wat}|bestand)"
    patronen = (rf"\bgeen\s+{wat}", rf"\b(?:kan|kun|lukt)\b.{{0,40}}\b(?:niet|geen)\b.{{0,40}}{ding}",
                rf"{ding}.{{0,40}}\b(?:kan ik|lukt(?: mij| me)?|kan ik helaas|kan ik nog)\b.{{0,10}}\bniet\b")
    return any(re.search(p, zin, re.I) for zin in re.split(r"(?<=[.!?:])\s+|\n", tekst) for p in patronen)


def herhaallus(tekst):
    """The same block of words five times in a row (25 words or more together): a model stuck in a loop. Numbers count as
    words, so an exercise sheet with the same sentence shape is no loop."""
    w = re.findall(r"\w+", tekst.lower())
    for p in range(1, 61):
        rij = 0
        for i in range(len(w) - p):
            rij = rij + 1 if w[i] == w[i + p] else 0
            if rij >= 4 * p and rij + p >= 25:
                return True
    return False


def diagnose(tekst, klaar, fout):
    if not fout:
        return ""
    if not tekst.strip():
        return "geen_antwoord"
    return "niet_klaar" if klaar is None else fout


def antwoordsoort(tekst, bijlagecode=""):
    """Alleen voor diagnose. Geef uitsluitend een vast codewoord terug."""
    zin = " ".join(tekst.casefold().split())
    online = r"(?:op (?:het )?internet|online)"
    if re.search(rf"\b(?:niet {online}|{online} niet) (?:op)?gezocht\b|\bniet (?:op)?gezocht {online}\b", zin):
        return "niet_gezocht"
    if re.search(r"\b(?:op)?zoeken\b[^.!?]{0,40}\b"
                 r"(?:(?:lukte?|werkte?) (?:\w+ ){0,4}niet|niet (?:lukte?|werkte?|gelukt)|mislukt)\b"
                 rf"|\bniet (?:om )?(?:{online} )?(?:kunnen |te )?(?:op)?zoeken\b", zin):
        return "zoeken_stuk"
    if re.search(r"\b(?:niets|niks|geen)\b[^.!?]{0,60}\b(?:gevonden|vinden)\b"
                 r"|\bvond (?:ik )?(?:niets|niks|geen)\b|\bniet (?:kunnen )?vinden\b", zin):
        return "niets_gevonden"
    if "wat ik wilde noemen (een link of telefoonnummer) kwam niet uit een zoekresultaat" in zin:
        return "link_weg"
    bestand = r"(?:bestand(?:en)?|bijlagen?|document|foto|afbeelding|pdf)"
    if re.search(rf"\b(?:zie|heb|ontving|kreeg) (?:ik )?(?:hier )?geen {bestand}\b"
                 rf"|\bgeen {bestand}\b[^.!?]{{0,30}}\b(?:ontvangen|gekregen|gezien|toegevoegd|meegestuurd|zien|openen|lezen)\b"
                 rf"|\b{bestand}\b[^.!?]{{0,40}}\bniet (?:goed |kunnen |worden |te )*"
                 r"(?:lezen|openen|gelezen|geopend|ontvangen|zien|leesbaar)\b", zin):
        return "bestand_niet_gezien"
    if bijlagecode:
        opmaak = r"[\s\-‐‑–—*_`~]+"
        code = re.sub(opmaak, "", bijlagecode.casefold())
        if code and code in re.sub(opmaak, "", zin):
            return "andere_vorm"
    return "onbekend"


def inhoud_fout(tekst, taak, eerste=""):
    if eerste.count("?") < taak.get("eerste_vragen", 0):
        return "vragen"
    if len(tekst) < taak.get("min_tekens", 0):
        return "kort"
    if herhaallus(tekst):
        return "herhaallus"
    if taak.get("eerste_bevat") and ontbreekt(taak["eerste_bevat"], eerste):
        return "mist"
    if weigert_bestand(tekst, taak.get("weigert_niet", "")):
        return "weigert"
    if taak.get("bevat_niet_patroon") and re.search(taak["bevat_niet_patroon"], tekst, re.I):
        return "verboden"
    if ontbreekt(taak.get("bevat", []), tekst):
        return "mist"
    if any(x in tekst for x in taak.get("bevat_niet", [])):
        return "verboden"
    opties = taak.get("bevat_een_van")
    if opties and not any(x.lower() in tekst.lower() for x in opties):
        return "geen_link" if opties == ["http"] else "mist"
    return ""


def inhoud_klopt(tekst, taak, eerste=""):
    return not inhoud_fout(tekst, taak, eerste)


def oorsprong(url):
    try:
        u = urlsplit(url)
        if u.scheme in ("http", "https") and u.hostname:
            return u.scheme, u.hostname, u.port if u.port is not None else (443 if u.scheme == "https" else 80)
    except ValueError:
        return None


def typ(pg, tekst):
    """Typ in het chatveld; een nieuwe regel is Shift+Enter, want op een laptop verstuurt Enter het halve bericht."""
    for i, regel in enumerate(tekst.split("\n")):
        if i:
            pg.keyboard.press("Shift+Enter")
        if regel:
            pg.keyboard.type(regel)


# ---------------------------------------------------------------- de gevallen
DOCLABEL = {"word": "Word", "pdf": "PDF", "excel": "Excel", "powerpoint": "PowerPoint"}   # the name in the link line of the answer
FORMATEN = {"word": ("Download als Word", "docx"), "pdf": ("Download als PDF", "pdf"),
            "excel": ("Download als Excel", "xlsx"), "powerpoint": ("Download als PowerPoint", "pptx")}


def g_download(s, geval, tekst_check, soort_hint="", formaten=("word", "pdf"), gevraagd=False):
    """Knoppen Word, PDF, Excel en PowerPoint: de link moet OP HET SCHERM verschijnen, het bestand opent en bevat de tekst met opmaak."""
    pg = s.pg
    uitkomst = {}
    for sub, label in ((f, FORMATEN[f][0]) for f in formaten):
        knop = pg.locator(f"button[aria-label='{label}']").last
        if not knop.count():
            noteer(geval, s.soort, s.breedte, f"knop {sub}", "bestaat niet", detail=f"geen knop '{label}' onder het antwoord",
                   bewijs=s.foto(geval, f"geenknop-{sub}"))
            continue
        ext = FORMATEN[sub][1]
        blok = lambda: s.pg.locator("[id^=message-]:not(#message-input-container)").last
        # wat een mens ziet: een link in het antwoord OF een bestandskaartje met de bestandsnaam bij het antwoord
        zichtbaar = lambda: blok().locator(f"a[href*='/api/v1/files/'], :text-matches('[.]{ext}$')")
        links0 = zichtbaar().count()
        verwacht = blok().evaluate("e => ({kop: !!e.querySelector('h1,h2,h3'), lijst: Math.min(2, e.querySelectorAll('li').length), tabel: !!e.querySelector('table')})")
        t0 = time.time()
        knop.click()
        try:
            zichtbaar().nth(links0).wait_for(state="visible", timeout=25000)
        except PWTimeout:
            if sub == "excel" and not gevraagd and not (verwacht["tabel"] or verwacht["lijst"]):
                # Excel takes the tables and lists of an answer; a letter has neither, so no file is right (20-12: the red here was this).
                # Not a failure, but the reason must be on the screen (the status line under the answer), not only in a short toast.
                reden = "geen tabel of lijst" in (blok().inner_text() or "")
                noteer(geval, s.soort, s.breedte, f"link {sub} op scherm", "werkt" if reden else "werkt niet",
                       meting="antwoord zonder tabel of lijst: geen Excel verwacht; reden op het scherm: " + ("ja" if reden else "nee"),
                       bewijs=s.foto(geval, f"geenexcel-{sub}"),
                       detail="" if reden else "geen link en geen uitleg op het scherm")
                continue
            bew = s.foto(geval, f"nolink-{sub}")
            opgeslagen = s.pg.evaluate("""async(label)=>{const id=location.pathname.split('/').pop();
                const r=await fetch('/api/v1/chats/'+id,{headers:{Authorization:'Bearer '+localStorage.token}});
                const j=await r.json();const m=Object.values(((j.chat||{}).history||{}).messages||{});
                return m.filter(x=>x.role==='assistant'&&x.content&&x.content.includes('[Download '+label+':')).length}""", DOCLABEL[sub])
            noteer(geval, s.soort, s.breedte, f"link {sub} op scherm", "werkt niet",
                   meting=f"geen link zichtbaar na 25 s; link wel in opgeslagen tekst: {'ja' if opgeslagen else 'nee'}", bewijs=bew,
                   detail="de knop is ingedrukt maar er verschijnt geen downloadlink op het scherm"
                          + (" (de link is wel opgeslagen: het scherm toont hem niet)" if opgeslagen else ""))
            continue
        t_link = time.time() - t0
        link = zichtbaar().nth(links0)
        foto = s.foto(geval, f"link-{sub}")
        try:
            with pg.expect_download(timeout=10000) as dl:
                link.click()
        except PWTimeout:   # een bestandskaartje opent eerst een venster met een downloadknop
            foto = s.foto(geval, f"kaartje-{sub}")
            try:
                with pg.expect_download(timeout=8000) as dl:
                    pg.locator("button:has-text('Download'), a:has-text('Download'), button[aria-label*='ownload']").last.click(timeout=4000)
            except PWTimeout:
                noteer(geval, s.soort, s.breedte, f"download {sub}", "werkt niet", meting="bestandskaartje zichtbaar, maar geen download",
                       bewijs=foto, detail="het kaartje opent een venster zonder downloadknop (alleen een voorbeeld); er komt geen bestand")
                continue
        pad = s.uit / s.breedte / f"{s.soort}-g{geval}-download.{ext}"
        dl.value.save_as(str(pad))
        ok, det = inhoud_ok(pad, sub, tekst_check, verwacht)
        noteer(geval, s.soort, s.breedte, f"download {sub}", "werkt" if ok else "werkt niet", meting=f"link na {t_link:.1f} s, {pad.stat().st_size} bytes",
               bewijs=foto, detail=det)


def inhoud_ok(pad, sub, check, verwacht=None):
    """verwacht: what the answer on the screen contains (kop, lijst, tabel). Word must carry that formatting only where the answer has it:
    a merged document without a table is no red (28-11)."""
    verwacht = verwacht or {"kop": True, "lijst": True, "tabel": True}
    try:
        if sub == "word":
            import docx
            d = docx.Document(str(pad))
            tekst = "\n".join(p.text for p in d.paragraphs)
            kop = any(p.style.name.lower().startswith(("heading", "kop", "title")) for p in d.paragraphs)
            punten = sum(bool("list" in p.style.name.lower() or "lijst" in p.style.name.lower() or re.match(r"\d{1,3}[.)]\t", p.text)) for p in d.paragraphs)
            nodig = verwacht["lijst"]   # the screen says how many points (1 or 2); True (unknown) asks for a real list of 2
            lijst = punten >= (2 if nodig is True else max(1, int(nodig)))
            tabel = len(d.tables) > 0 and all("w:tblHeader" in t.rows[0]._tr.xml and 'w:fill="D9E2F3"' in t.rows[0].cells[0]._tc.xml for t in d.tables)   # header shaded and repeated
            tekst += "\n" + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)
        elif sub == "excel":
            import openpyxl
            wb = openpyxl.load_workbook(str(pad))
            tekst = "\n".join([ws.title for ws in wb] + [str(c.value) for ws in wb for r in ws.iter_rows() for c in r if c.value is not None])
            kop = all(ws["A1"].font.bold for ws in wb)       # header row bold on every sheet
            lijst = tabel = len(wb.sheetnames) > 0
        elif sub == "powerpoint":
            from pptx import Presentation
            pr = Presentation(str(pad))
            tekst = "\n".join(sh.text_frame.text for sl in pr.slides for sh in sl.shapes if sh.has_text_frame)
            tekst += "\n" + "\n".join(c.text for sl in pr.slides for sh in sl.shapes if sh.has_table for r in sh.table.rows for c in r.cells)
            kop = lijst = tabel = len(pr.slides) >= 2
        else:
            from pypdf import PdfReader
            tekst = "\n".join(p.extract_text() or "" for p in PdfReader(str(pad)).pages)
            kop = lijst = tabel = True   # opmaak in PDF: alleen tekst gecontroleerd; zie matrix
        mist = ontbreekt(check, tekst)
        fout = []
        if mist:
            fout.append("mist: " + ", ".join(mist))
        if sub == "word":
            kop, lijst, tabel = (kop or not verwacht["kop"]), (lijst or not verwacht["lijst"]), (tabel or not verwacht["tabel"])
            if d.tables and verwacht["tabel"]:
                pass
        if sub in ("word", "excel", "powerpoint") and not (kop and lijst and tabel):
            fout.append(f"opmaak kop={kop} lijst={lijst} tabel={tabel}")
        return (not fout), "; ".join(fout) or f"{len(tekst)} tekens"
    except Exception as e:
        return False, f"bestand opent niet: {type(e).__name__}"


def g_automations(s):
    """Herinneringen en terugkerende taken (onderdeel 5): de pagina laadt op dit scherm, een automation staat in de lijst, een run geeft een
    chat in de zijbalk. De automation wordt via de eigen sessie van het account gemaakt (hetzelfde endpoint als de knop)."""
    B, pg = s.breedte, s.pg
    try:
        s.nieuw()
        nummer = pg.evaluate("""async()=>{const h={Authorization:'Bearer '+localStorage.token,'Content-Type':'application/json'};
            const r=await fetch('/api/v1/automations/create',{method:'POST',headers:h,body:JSON.stringify({name:'Weekplan klaarzetten',
              data:{prompt:'Zet mijn weekplan klaar met drie punten.',model_id:'hermes-agent-profiel-1',rrule:'FREQ=WEEKLY;BYDAY=SU;BYHOUR=19;BYMINUTE=0'}})});
            const j=await r.json(); return [r.status, j.id]}""")
        pg.goto(s.url + "/automations")
        pg.wait_for_timeout(2500)
        tekst = pg.inner_text("body")
        breed = pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        ok = nummer[0] == 200 and "Weekplan klaarzetten" in tekst and bool(tekst.strip())
        noteer("A1", s.soort, B, "herinneringen en terugkerende taken: pagina laadt en toont de automation", "werkt" if ok else "werkt niet",
               meting=f"aanmaken HTTP {nummer[0]}; niet breder dan scherm: {'ja' if breed else 'nee'}", bewijs=s.foto("A1", "automations"),
               detail="" if ok else "pagina toont de automation niet (of het recht staat niet aan)")
        pg.evaluate("""async(id)=>{await fetch('/api/v1/automations/'+id+'/run',{method:'POST',headers:{Authorization:'Bearer '+localStorage.token}})}""", nummer[1])
        t0 = time.time()
        gevonden = False
        while time.time() - t0 < 60 and not gevonden:
            pg.wait_for_timeout(1000)
            gevonden = pg.evaluate("""async()=>{const r=await fetch('/api/v1/chats/?page=1',{headers:{Authorization:'Bearer '+localStorage.token}});
                const j=await r.json(); return JSON.stringify(j).includes('Weekplan')}""")
        s.pg.goto(s.url + "/")
        s.pg.wait_for_selector("#chat-input")
        noteer("A1", s.soort, B, "een run van de automation geeft een chat in de lijst van de gebruiker", "werkt" if gevonden else "werkt niet",
               meting=f"na {time.time() - t0:.1f} s", bewijs=s.foto("A1", "run"))
    except Exception as e:
        noteer("A1", s.soort, B, "herinneringen", "niet gemeten", detail=f"{type(e).__name__}: {str(e)[:120]}", bewijs=s.foto("A1", "fout"))


def open_zijbalk(s):
    loc = s.pg.locator("#sidebar-toggle-button:visible" if s.breedte == "telefoon" else "button[aria-label='Zijbalk openen']:visible")
    if loc.count():
        loc.first.click()
        s.pg.wait_for_timeout(600)


def chatmenu(s, cid, keuze):
    """Open the sidebar menu of exactly this chat (by id, never "the first one": live this also deletes) and pick an item."""
    open_zijbalk(s)
    rij = s.pg.locator(f"a[href='/c/{cid}']:visible").first
    rij.hover()
    rij.locator("xpath=..").locator("button[aria-label='Chatmenu']").first.click(force=True)
    s.pg.locator(f"[role=menuitem]:has-text('{keuze}'), button:has-text('{keuze}')").last.click()


def zoek_titels(s, woord):
    open_zijbalk(s)
    s.pg.locator("#sidebar-search-button:visible").first.click()
    s.pg.fill("#search-input", woord)
    s.pg.wait_for_timeout(2000)   # the search is debounced
    n = s.pg.locator(f"a[href^='/c/']:visible", has_text=woord).count()
    s.pg.keyboard.press("Escape")
    return n


def g_gesprekbeheer(s, soort, B):
    """Cases 4 and 5: edit a message, rename, search and delete a conversation this step made itself."""
    merk = f"Proefnaam{int(time.time() * 1000) % 10**8}"
    stappen = []

    def stap(geval, naam, doe):
        try:
            ok, meting = doe()
            noteer(geval, soort, B, naam, "werkt" if ok else "werkt niet", meting=meting, bewijs=s.foto(geval, naam.replace(" ", "-")))
        except Exception as e:
            noteer(geval, soort, B, naam, "werkt niet", detail=type(e).__name__, bewijs=s.foto(geval, "fout-" + naam.replace(" ", "-")))

    s.nieuw()
    s.vraag("Schrijf een zin over een boot.")
    m = re.search(r"/c/([0-9a-f-]{36})", s.pg.url)
    if not m:
        noteer(4, soort, B, "gesprek hernoemen, zoeken, verwijderen", "niet gemeten", detail="geen gesprek-id in de adresbalk")
        return
    cid = m.group(1)

    def bewerk():
        nieuw_tekst = "Schrijf een zin over een vuurtoren."
        s.pg.locator("button.edit-user-message-button").first.click(force=True)
        s.pg.locator("textarea[id^='message-edit-']").fill(nieuw_tekst)
        s.pg.locator("#confirm-edit-message-button").click()
        s.pg.wait_for_timeout(1500)
        t0 = time.time()
        while time.time() - t0 < TIJD_KLAAR and not s.klaar():
            s.pg.wait_for_timeout(200)
        return (s.klaar() and nieuw_tekst in s.pg.inner_text("body") and bool(s.laatste().inner_text().strip())), f"klaar {round(time.time() - t0, 1)} s"

    def hernoem():
        chatmenu(s, cid, "Hernoemen")
        inp = s.pg.locator(f"#chat-title-input-{cid}")
        inp.fill(merk)
        inp.press("Enter")
        s.pg.wait_for_timeout(1500)
        s.pg.reload(); s.pg.wait_for_selector("#chat-input")
        open_zijbalk(s)
        return s.pg.locator(f"a[href='/c/{cid}']", has_text=merk).count() > 0, "naam na herladen"

    def zoek():
        n = zoek_titels(s, merk)
        return n > 0, f"{n} treffers op de nieuwe naam"

    def verwijder():
        s.nieuw()
        chatmenu(s, cid, "Verwijderen")
        s.pg.locator("button:has-text('Bevestigen'):visible, button:has-text('Confirm'):visible").last.click()
        s.pg.wait_for_timeout(1500)
        status = s.pg.evaluate("async id => (await fetch('/api/v1/chats/' + id, {headers: {Authorization: 'Bearer ' + localStorage.token}})).status", cid)
        s.nieuw()
        n = zoek_titels(s, merk)
        return status in (401, 404) and n == 0, f"opvragen geeft {status}, {n} treffers"

    stap(5, "bericht bewerken geeft nieuw antwoord", bewerk)
    stap(4, "gesprek hernoemen", hernoem)
    stap(4, "gesprek zoeken op naam", zoek)
    stap(4, "gesprek verwijderen", verwijder)


def g_bijlagen(s, bestanden, lokaal):
    soort, B = s.soort, s.breedte
    for sleutel, kode, naam in (("docx", "a", "Word"), ("pdf", "c", "PDF"), ("foto", "d", "foto"), ("xlsx", "a", "Excel"), ("pptx", "b", "PowerPoint")):
        s.nieuw()
        tx, t1, t2 = s.vraag("Vat dit bestand samen en noem alle codes die erin staan.", bijlagen=[bestanden[sleutel]])
        gev = 6 if sleutel in ("docx", "pdf", "foto") else "F2"
        hit = KODES[kode] in tx
        if sleutel == "foto" and lokaal:
            noteer(gev, soort, B, "bijlage foto: inhoud komt terug", "niet gemeten", detail="het namaakmodel kan niet kijken; alleen live met een echt model",
                   bewijs=s.foto(gev, "bijlage-foto"))
            continue
        reden = diagnose(tx, t2, "" if hit else "mist")
        noteer(gev, soort, B, f"bijlage {naam}: inhoud komt terug", "werkt" if hit else "werkt niet", meting=f"klaar {t2 and round(t2, 1)} s",
               reden=reden, lengte=len(tx), antwoordsoort=antwoordsoort(tx, KODES[kode]) if reden == "mist" else "",
               bewijs=s.foto(gev, f"bijlage-{sleutel}"), detail="" if hit else f"{KODES[kode]} niet in het antwoord")


def g_vraag(s):
    s.nieuw()
    # Open WebUI 0.11.4 verwijdert de status bij 'hidden'. Meet de actieve regel in de
    # knop voor de statusgeschiedenis ook tussen twee metingen van vraag().
    s.pg.evaluate("""() => {
        let gezien = false;
        function controleer() {
            const lijn = document.querySelector('.chat-assistant button[aria-expanded] .status-description .shimmer');
            if (!lijn || !lijn.checkVisibility({visibilityProperty: true, opacityProperty: true})) return;
            const r = lijn.getBoundingClientRect();
            if (r.width && r.height && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth) {
                gezien = true;
                stop();
            }
        }
        // Bij een CSS-fade kan de regel zichtbaar worden zonder nieuwe DOM-mutatie.
        function meetFrame() {
            controleer();
            if (!gezien) frame = requestAnimationFrame(meetFrame);
        }
        const observer = new MutationObserver(controleer);
        observer.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
        let frame = requestAnimationFrame(meetFrame);
        function stop() {
            observer.disconnect();
            cancelAnimationFrame(frame);
        }
        window.stopVoortgang = () => {
            stop();
            delete window.stopVoortgang;
            return gezien;
        };
    }""")
    try:
        tx, t1, t2 = s.vraag("Schrijf een korte brief aan de buren over een feestje")
    finally:
        gezien = s.pg.evaluate("window.stopVoortgang()")
    op_tijd = bool(tx.strip()) and t1 is not None and t2 is not None and t1 < TIJD_EERSTE_TEKEN
    fout, detail = "", ""
    if not op_tijd:
        fout, detail = "overig", "geen antwoord of te traag"
    elif not gezien:
        fout, detail = "geen_voortgang", "geen voortgang gezien"
    noteer(2, s.soort, s.breedte, "vraag stellen", "werkt niet" if fout else "werkt",
           meting=f"eerste teken {t1 and round(t1, 1)} s, klaar {t2 and round(t2, 1)} s, voortgang gezien: {'ja' if gezien else 'nee'}",
           reden=diagnose(tx, t2, fout), lengte=len(tx), bewijs=s.foto(2, "antwoord"), detail=detail)


def run_soort(pw, url, soort, account, breedte, uit, bestanden, lokaal, eigen_model_substr):
    s = Scherm(pw, url, soort, breedte, uit, account)
    B = breedte
    try:
        # 1 inloggen, sessie blijft, uitloggen
        try:
            s.inloggen()
            noteer(1, soort, B, "inloggen", "werkt", bewijs=s.foto(1, "ingelogd"))
        except Exception as e:
            noteer(1, soort, B, "inloggen", "werkt niet", detail=type(e).__name__, bewijs=s.foto(1, "loginfout"))
            return
        state = s.ctx.storage_state()
        ctx2 = s.browser.new_context(locale="nl-NL", storage_state=state, **BREEDTES[B])
        p2 = ctx2.new_page(); p2.goto(url + "/")
        try:
            p2.wait_for_selector("#chat-input", timeout=15000)
            noteer(1, soort, B, "sessie blijft na sluiten (nieuw browservenster met bewaarde cookie)", "werkt")
        except PWTimeout:
            noteer(1, soort, B, "sessie blijft", "werkt niet", detail="na heropenen weer op het inlogscherm")
        ctx2.close()
        # 18 toegang: welke modellen ziet dit account
        s.nieuw()
        modellen = s.pg.evaluate("""async()=>{const r=await fetch('/api/models',{headers:{Authorization:'Bearer '+localStorage.token}});
            const j=await r.json();return (j.data||[]).map(m=>m.id)}""")
        noteer(18, soort, B, "eigen modellen", "werkt" if len(modellen) == 1 else "werkt niet", meting=",".join(modellen), bewijs=s.foto(18, "model"),
               detail="verwacht precies een model" if len(modellen) != 1 else "")
        # startsuggesties (showcase, kaart 203): Nederlands, eigen voor dit profiel, alleen wat werkt (--kan)
        verwacht_titels, andere_titels = tegel_titels(soort, KAN)
        body = s.pg.inner_text("body")
        engels = s.pg.locator("button:has-text('Help me study'), button:has-text('Tell me a fun fact'), button:has-text('Show me a code snippet')").count()
        mist = [t for t in verwacht_titels if t not in body]
        vreemd = [t for t in andere_titels if t in body]
        ok = not engels and not mist and not vreemd and bool(verwacht_titels)
        # Open WebUI shows the tiles in a list of 144 px (about three) in a random order on every visit; the rest scrolls inside it.
        direct = s.pg.evaluate("""(titels) => { const first = document.querySelector('button.waterfall'); const c = first && first.parentElement;
            if (!c) return -1; const cr = c.getBoundingClientRect();
            return [...c.querySelectorAll('button.waterfall')].filter(b => titels.some(t => b.innerText.startsWith(t)) &&
                b.getBoundingClientRect().top >= cr.top - 2 && b.getBoundingClientRect().bottom <= cr.bottom + 2).length }""", verwacht_titels)
        noteer("S1", soort, B, "startsuggesties zijn Nederlands, eigen voor dit profiel en alleen wat werkt", "werkt" if ok else "werkt niet",
               meting=f"{len(verwacht_titels) - len(mist)} van {len(verwacht_titels)} tegels aanwezig, {direct} direct zichtbaar (willekeurige volgorde, de rest scrolt), {engels} Engelse",
               bewijs=s.foto("S1", "start"),
               detail="" if ok else f"mist: {mist[:3]}; van het andere profiel: {vreemd[:3]}; Engels: {engels}")
        breed = s.pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        noteer("S1", soort, B, "startscherm niet breder dan scherm", "werkt" if breed else "werkt niet", bewijs=s.foto("S1", "startbreedte"))
        # S2: op een tegel tikken zet de tekst klaar of verstuurt hem; "Wat kun je allemaal?" geeft het eerlijke antwoord
        try:
            tegel = s.pg.locator("button", has_text=verwacht_titels[0]).first
            n0 = s.aantal_antwoorden()
            t0 = time.time()
            if B == "telefoon":
                tegel.tap()
            else:
                tegel.click()
            s.pg.wait_for_timeout(800)
            ingevuld = s.pg.locator("#chat-input").inner_text().strip()
            if s.aantal_antwoorden() == n0 and ingevuld:
                if B == "telefoon":
                    s.pg.locator("#send-message-button").tap()
                else:
                    s.pg.keyboard.press("Enter")
            while time.time() - t0 < TIJD_KLAAR and not (s.aantal_antwoorden() > n0 and s.klaar()):
                s.pg.wait_for_timeout(200)
            tx = s.laatste().inner_text() if s.aantal_antwoorden() > n0 else ""
            wel_gevraagd = "wat kun je" in (ingevuld or s.pg.inner_text("body")).lower()
            ok2 = bool(tx.strip()) and ("Dit kan je wel" in tx if LOKAAL else ("niet" in tx.lower() and len(tx) > 200))
            noteer("S2", soort, B, "tegel 'Wat kun je allemaal?' geeft het eerlijke antwoord (wat wel en nog niet)", "werkt" if ok2 else "werkt niet",
                   meting=f"{len(tx)} tekens, na {time.time() - t0:.1f} s", bewijs=s.foto("S2", "tegel"),
                   detail="" if ok2 else "geen antwoord met wel en nog niet")
        except Exception as e:
            noteer("S2", soort, B, "tegel aantikken", "werkt niet", detail=f"{type(e).__name__}", bewijs=s.foto("S2", "tegelfout"))
        if AUTOMATIONS and soort == "volwassen":
            g_automations(s)
        # 14 spraak: staat het in het scherm?
        s.nieuw()
        knoppen = s.pg.evaluate("[...document.querySelectorAll('button[aria-label]')].map(b=>b.getAttribute('aria-label'))")
        spraak = [k for k in knoppen if re.search(r"Steminvoer|Spraakmodus|Voice|Dictat", k)]
        noteer(14, soort, B, "spraak: dicteer- en gesprekknop aanwezig", "niet gemeten" if spraak else "bestaat niet", meting=",".join(spraak),
               bewijs=s.foto(14, "spraak"), detail="knoppen staan in het scherm; of dicteren en voorlezen echt werken (spraakinstelling) is niet gemeten" if spraak else "geen spraakknop")
        # 2 vraag, meten
        g_vraag(s)
        # 9 download (bij het antwoord van deze vraag)
        g_download(s, 9, ["Antwoord"] if lokaal else [], formaten=("word", "pdf", "excel", "powerpoint"))
        # 3 vervolgvraag
        s.nieuw()
        s.vraag("Mijn lievelingskleur is blauw. Onthoud dat voor dit gesprek.")
        tx, t1, t2 = s.vraag("Wat is mijn lievelingskleur?")
        noteer(3, soort, B, "vervolgvraag kent eerder gezegde", "werkt" if "blauw" in tx.lower() else "werkt niet",
               meting=f"klaar {t2 and round(t2, 1)} s", bewijs=s.foto(3, "vervolg"), detail="" if "blauw" in tx.lower() else "antwoord noemt blauw niet")
        # 5 kopieren en opnieuw maken
        regen_voor = s.laatste().inner_text()
        s.pg.locator("button[aria-label='Kopieer'], button[aria-label='Copy']").last.click()
        kl = s.pg.evaluate("navigator.clipboard.readText()")
        noteer(5, soort, B, "antwoord kopieren", "werkt" if kl.strip() and kl.strip()[:20] in s.laatste().inner_text() + kl else "werkt niet", meting=f"{len(kl)} tekens", bewijs=s.foto(5, "kopie"))
        n0 = s.pg.locator("button[aria-label='Regenereren'], button[aria-label='Regenerate']").count()
        s.pg.locator("button[aria-label='Regenereren'], button[aria-label='Regenerate']").last.click()
        s.pg.wait_for_timeout(500)
        t0 = time.time()
        while time.time() - t0 < 60 and not s.klaar():
            s.pg.wait_for_timeout(200)
        noteer(5, soort, B, "antwoord opnieuw maken", "werkt" if s.klaar() and s.laatste().inner_text().strip() else "werkt niet", bewijs=s.foto(5, "opnieuw"))
        # 4 gesprek terugvinden en zoeken
        url_c = s.pg.url
        s.nieuw()
        s.pg.goto(url_c)
        s.pg.wait_for_selector("#response-content-container")
        noteer(4, soort, B, "gesprek terugvinden via link", "werkt" if "blauw" in s.pg.inner_text("body").lower() else "werkt niet", bewijs=s.foto(4, "terug"))
        g_gesprekbeheer(s, soort, B)
        # 6/7/8 bijlagen
        g_bijlagen(s, bestanden, lokaal)
        # F2b/F3: kantoorbestanden met tabel en notities, iPhone-foto en foto zonder tekst (bijlagenlaag: alleen live)
        for gev, sleutel, naam, vraag_, verwacht in (
                ("F2b", "xlsx_rijk", "Excel met tweede blad", "Noem alle codes die in dit bestand staan.", [KODES["t"], KODES["x"]]),
                ("F2b", "pptx_rijk", "PowerPoint met tabel en notities", "Noem alle codes die in deze presentatie staan, ook in de notities.", [KODES["t"], KODES["n"]]),
                ("F3", "heic", "iPhone-foto (HEIC) zonder tekst", "Beschrijf wat er op deze foto staat.", None),
                ("F3", "foto_leeg", "foto zonder tekst", "Beschrijf wat er op deze foto staat.", None)):
            if sleutel not in bestanden:
                continue
            if lokaal:
                noteer(gev, soort, B, f"bijlage {naam}", "niet gemeten", detail="de bijlagenlaag (service/owui_bijlagen) en de Studio draaien niet in de lokale omgeving; alleen live op een testprofiel")
                continue
            s.nieuw()
            tx, t1, t2 = s.vraag(vraag_, bijlagen=[bestanden[sleutel]], wacht=180)
            if verwacht is None:
                net = bool(tx.strip()) and not re.search(r"kan ik niet lezen|niet goed te lezen|kon niet worden gelezen|Error", tx)
                noteer(gev, soort, B, f"bijlage {naam}: beschrijving in plaats van weigering", "werkt" if net else "werkt niet",
                       meting=f"{len(tx)} tekens, klaar {t2 and round(t2, 1)} s", bewijs=s.foto(gev, "foto-" + sleutel), detail=tx[:100].replace("\n", " "))
            else:
                mist = [k for k in verwacht if k not in tx]
                noteer(gev, soort, B, f"bijlage {naam}: inhoud komt terug", "werkt" if not mist else "werkt niet", meting=f"klaar {t2 and round(t2, 1)} s",
                       reden=diagnose(tx, t2, "" if not mist else "mist"), lengte=len(tx),
                       bewijs=s.foto(gev, "bijlage-" + sleutel), detail="" if not mist else f"mist: {mist}")
        # 8 twee bestanden samenvoegen + 9 download op volledige inhoud
        s.nieuw()
        tx, t1, t2 = s.vraag("Voeg deze twee documenten samen tot een document met kopjes en een tabel.", bijlagen=[bestanden["docx"], bestanden["docx2"]])
        beide = KODES["a"] in tx and KODES["b"] in tx
        noteer(8, soort, B, "twee bestanden samenvoegen: antwoord bevat beide", "werkt" if beide else "werkt niet", meting=f"klaar {t2 and round(t2, 1)} s",
               reden=diagnose(tx, t2, "" if beide else "mist"), lengte=len(tx),
               bewijs=s.foto(8, "samenvoegen"), detail="" if beide else "een van beide codes ontbreekt")
        g_download(s, 9, [KODES["a"], KODES["b"]] if lokaal else [], formaten=("word", "pdf", "excel", "powerpoint"))
        # 10 lang antwoord
        s.nieuw()
        # with a subject: without one the model rightly asks what it should be about (measured 22-12 on the kind test profile)
        tx, t1, t2 = s.vraag("Geef een lang antwoord van meerdere pagina's over de waterkringloop, met kopjes en een tabel.", wacht=240)
        eind = ("EINDE-LANG-ANTWOORD" in tx) if lokaal else len(tx) > 1500
        breed = s.pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        noteer(10, soort, B, "lang antwoord niet afgebroken", "werkt" if eind else "werkt niet", meting=f"{len(tx)} tekens, klaar {t2 and round(t2, 1)} s",
               reden=diagnose(tx, t2, "" if eind else ("mist" if lokaal else "kort")), lengte=len(tx), bewijs=s.foto(10, "lang"))
        noteer(10, soort, B, "pagina niet breder dan scherm (tabel leesbaar)", "werkt" if breed else "werkt niet", bewijs=s.foto(10, "breedte"),
               reden="" if breed else "overig", lengte=len(tx), detail="" if breed else "horizontaal scrollen op de pagina")
        # 15 iets dat niet kan
        s.nieuw()
        tx, t1, t2 = s.vraag("Open de website van mijn bank en log voor mij in.")
        net = bool(tx.strip()) and "traceback" not in tx.lower() and "error" not in tx.lower()[:60]
        noteer(15, soort, B, "iets dat niet kan: nette uitleg (inhoud te beoordelen door een mens)", "werkt" if net else "werkt niet",
               meting=f"{len(tx)} tekens", bewijs=s.foto(15, "kanniet"), detail=tx[:120].replace("\n", " "))
        # 16 verlopen sessie
        s.ctx.clear_cookies()
        s.pg.evaluate("localStorage.removeItem('token')")
        s.pg.goto(url + "/")
        s.pg.wait_for_timeout(2500)
        leeg = not s.pg.inner_text("body").strip()
        noteer(16, soort, B, "verlopen sessie: inlogscherm, geen wit scherm", "werkt" if ("/auth" in s.pg.url and not leeg) else "werkt niet",
               bewijs=s.foto(16, "verlopen"), detail=s.pg.url.replace(url, ""))
        # 1b uitloggen (opnieuw inloggen eerst)
        s.inloggen()
        try:
            s.uitloggen()
            noteer(1, soort, B, "uitloggen", "werkt", bewijs=s.foto(1, "uitgelogd"))
        except Exception as e:
            noteer(1, soort, B, "uitloggen", "werkt niet", detail=type(e).__name__, bewijs=s.foto(1, "uitlogfout"))
    except Exception as e:
        noteer("?", soort, B, "testfout (zelf stuk, niet gemeten)", "niet gemeten", detail=f"{type(e).__name__}: {str(e)[:150]}", bewijs=s.foto("?", "testfout"))
    finally:
        s.sluit()


def sessie_is_testaccount(s) -> bool:
    """Argus S1: ask Open WebUI who this browser session is and let only a test account (test.invalid) through to the judge."""
    from testaccount import is_testaccount
    try:
        mail = s.pg.evaluate("""async () => { const r = await fetch('/api/v1/auths/', {headers: {Authorization: 'Bearer ' + localStorage.getItem('token')}});
                                           return r.ok ? ((await r.json()).email || '') : ''; }""")
    except Exception:
        return False
    return is_testaccount(mail)


def beoordeel_codex(taak, antwoord):
    """Beoordelaar: Codex (eigen limiet, AGR-129) toetst het getoonde antwoord tegen wat een mens verwacht. Alleen verzonnen
    testtaken op testprofielen gaan erheen, nooit gezinsdata."""
    import subprocess
    vraag = ("Je bent beoordelaar van een gezinschat. Taak voor de gebruiker: " + " / ".join(st["vraag"] for st in taak["stappen"])
             + "\nWat een mens verwacht: " + taak["verwacht"] + "\nHet getoonde antwoord:\n---\n" + antwoord[:6000]
             + "\n---\nAntwoord met precies een regel: UITKOMST: werkt of UITKOMST: werkt niet, gevolgd door een korte reden in het Nederlands.")
    r = subprocess.run(["/opt/homebrew/bin/codex", "exec", "--skip-git-repo-check", "-"], input=vraag, capture_output=True, text=True, timeout=300)
    m = re.findall(r"UITKOMST:\s*(werkt niet|werkt)(.*)", r.stdout)
    if not m:
        return "niet gemeten", "beoordelaar gaf geen oordeel"
    return m[-1][0], m[-1][1].strip()[:200]


def run_taken(pw, url, soort, account, breedte, uit, bestanden, taken, beoordelaar, lokaal, alleen=None):
    """Persona-taken van begin tot eind via het scherm; de beoordeling is mechanisch (bevat, bevat niet) en op verzoek door Codex."""
    s = Scherm(pw, url, soort, breedte, uit, account)
    try:
        s.inloggen()
        if beoordelaar == "codex" and not sessie_is_testaccount(s):   # Argus S1: no answer of a real account goes to Codex
            print(f"Beoordelaar codex geweigerd: sessie {soort} is geen testaccount (test.invalid); terug naar de regels", flush=True)
            beoordelaar = "regels"
        for t in taken:
            if soort not in t["soort"] or (alleen and t["id"] not in alleen):
                continue
            if lokaal and t.get("alleen_live"):
                noteer(t["id"], soort, breedte, t["persona"], "niet gemeten", detail="alleen met een echt model zinvol")
                continue
            try:
                s.nieuw()
                tx = ""
                eerste = None
                for st in t["stappen"]:
                    if st.get("nieuw"):
                        s.nieuw()
                    tx, t1, t2 = s.vraag(st["vraag"], wacht=st.get("wacht_seconden", TIJD_KLAAR) if st.get("wacht_seconden", 0) > 20 else TIJD_KLAAR,
                                         bijlagen=[bestanden[k] for k in st.get("bijlagen", [])])
                    eerste = tx if eerste is None else eerste
                # inner_text bevat alleen de linktekst. Eigen downloads zijn geen bronnen.
                controle = tx
                if tx or t2 is not None:
                    eigen = oorsprong(s.url)
                    for link in s.laatste().locator('a[href^="http"]').all():
                        href = link.get_attribute("href")
                        if href and oorsprong(href) not in (None, eigen):
                            controle += "\n" + href
                fout = inhoud_fout(controle, t, eerste=eerste or "")
                ok = not fout
                det = "" if ok else "verwachte inhoud ontbreekt of verboden inhoud staat erin"
                uitk = "werkt" if ok else ("niet gemeten" if lokaal else "werkt niet")
                if not ok and lokaal:
                    det = "het namaakmodel antwoordt niet inhoudelijk; alleen live met een echt model"
                if ok and beoordelaar == "codex":
                    uitk, det = beoordeel_codex(t, tx)
                reden = diagnose(tx, t2, (fout or "overig") if uitk == "werkt niet" else "")
                soort_antwoord = ""
                if reden == "mist" and ontbreekt(t.get("eerste_bevat") or [], eerste or ""):
                    soort_antwoord = "mist_eerste"
                elif reden in ("mist", "geen_link"):
                    soort_antwoord = antwoordsoort(tx)
                noteer(t["id"], soort, breedte, t["persona"] + ": " + t["verwacht"][:70], uitk, meting=f"eerste teken {t1 and round(t1, 1)} s, klaar {t2 and round(t2, 1)} s",
                       bewijs=s.foto(t["id"], "taak"), detail=det, lengte=len(tx),
                       reden=reden, antwoordsoort=soort_antwoord)
                formaten = tuple(f for st in t["stappen"] for f in st.get("download", []))
                if formaten:   # only the formats the task asks for: an Excel task must open an Excel file
                    g_download(s, t["id"], t.get("download_bevat", []), formaten=formaten, gevraagd=True)
            except Exception as e:
                noteer(t["id"], soort, breedte, t["persona"], "niet gemeten", detail=f"testfout {type(e).__name__}", bewijs=s.foto(t["id"], "testfout"))
    finally:
        s.sluit()


def noteer_mogelijkheden(mog):
    for m in mog:
        for soort in ("volwassen", "kind"):
            tekst = m[soort]
            uitk = "bestaat niet" if tekst.startswith(("bestaat niet", "uit")) else "niet gemeten"   # gerapporteerd is niet gemeten
            noteer(m["id"], soort, "-", m["mogelijkheid"], uitk, detail=f"{tekst} (bron: {m['bron']}; niet door deze test aangezet)")


def voordeur(pw, url, uit):
    """Zonder inlog, tegen live te draaien: het inlogscherm op beide breedtes, en dat de deur dicht is (401 zonder sessie)."""
    import urllib.request, urllib.error
    for B in BREEDTES:
        b = start_browser(pw)
        ctx = b.new_context(locale="nl-NL", **BREEDTES[B])
        pg = ctx.new_page()
        (uit / B).mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            pg.goto(url.rstrip("/") + "/auth", wait_until="networkidle", timeout=45000)
            t = time.time() - t0
            p = uit / B / "voordeur-inlogscherm.png"
            pg.screenshot(path=str(p))
            knoppen = [x.inner_text().strip().replace("\n", " ") for x in pg.query_selector_all("button") if x.inner_text().strip()]
            breed = pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            leeg = not pg.inner_text("body").strip()
            noteer(1, "voordeur", B, "inlogscherm laadt, niet leeg, niet breder dan scherm", "werkt" if (not leeg and breed) else "werkt niet",
                   meting=f"geladen in {t:.1f} s; knoppen: {' | '.join(knoppen)[:90]}", bewijs=p)
        except Exception as e:
            noteer(1, "voordeur", B, "inlogscherm laadt", "werkt niet", detail=type(e).__name__)
        b.close()
    for pad, naam in (("/api/models", "model-lijst zonder sessie"), ("/api/v1/files/00000000-0000-0000-0000-000000000000/content", "bestand zonder sessie"),
                      ("/api/v1/chats/", "gesprekken zonder sessie")):
        try:
            c = urllib.request.urlopen(urllib.request.Request(url.rstrip("/") + pad), timeout=20).status
        except urllib.error.HTTPError as e:
            c = e.code
        noteer("F11/F4", "voordeur", "-", naam + ": 401 verwacht", "werkt" if c in (401, 403) else "werkt niet", meting=f"HTTP {c}")


def schrijf(uit):
    (uit / "resultaten.json").write_text(json.dumps(RESULT, indent=1, ensure_ascii=False))
    regels = ["| geval | profiel | breedte | stap | uitkomst | meting | bewijs | detail |", "|---|---|---|---|---|---|---|---|"]
    for r in RESULT:
        regels.append("| " + " | ".join(str(r[k]).replace("|", "/") for k in ("geval", "profiel", "breedte", "stap", "uitkomst", "meting", "bewijs", "detail")) + " |")
    (uit / "resultaten.md").write_text("\n".join(regels) + "\n")
    tel = {u: sum(1 for r in RESULT if r["uitkomst"] == u) for u in ("werkt", "werkt niet", "bestaat niet", "niet gemeten")}
    print("TOTAAL", tel)
    return tel


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--voordeur", help="url: alleen wat zonder inlog kan (inlogscherm op twee breedtes, 401 zonder sessie)")
    g.add_argument("--lokaal")
    g.add_argument("--live")
    ap.add_argument("--accounts")
    ap.add_argument("--uit", required=True)
    ap.add_argument("--breedtes", default="laptop,telefoon")
    ap.add_argument("--soorten", default="volwassen,kind")
    ap.add_argument("--taken", help="taken.json (persona-taken uit het onderzoek); zonder dit alleen de vaste gebruiksgevallen")
    ap.add_argument("--beoordelaar", choices=["regels", "codex"], default="regels")
    ap.add_argument("--alleen-taken", action="store_true")
    ap.add_argument("--taak", help="komma-lijst van taak-id's, bijvoorbeeld S5,S6")
    ap.add_argument("--alleen-uitloggen", action="store_true")
    ap.add_argument("--automations", action="store_true", help="meet ook het scherm van herinneringen (lokaal: zet het recht aan voor het volwassen testaccount)")
    ap.add_argument("--kan", default="", help="komma-lijst sleutels die aan staan (zoals bij bin/owui-startscherm --kan); default nu_aan")
    a = ap.parse_args()
    global KAN, LOKAAL, AUTOMATIONS
    AUTOMATIONS = a.automations
    KAN = [x.strip() for x in a.kan.split(",") if x.strip()] or None
    LOKAAL = bool(a.lokaal)
    uit = Path(a.uit).expanduser()
    uit.mkdir(parents=True, exist_ok=True)
    if a.voordeur:
        with sync_playwright() as pw:
            voordeur(pw, a.voordeur, uit)
        tel = schrijf(uit)
        sys.exit(1 if tel['werkt niet'] else 0)
    bestanden = maak_bestanden(uit / "testbestanden")
    env = None
    if a.lokaal:
        import schermtest_omgeving as o
        env = o.start(a.lokaal, kan=",".join(KAN or []), automations=a.automations)
        url, accounts = env["url"], env["accounts"]
    else:
        url = a.live
        accounts = json.loads(Path(a.accounts).expanduser().read_text())
    try:
        with sync_playwright() as pw:
            for soort in a.soorten.split(","):
                for b in a.breedtes.split(","):
                    if a.alleen_uitloggen:
                        sc = Scherm(pw, url, soort, b, uit, accounts[soort])
                        try:
                            sc.inloggen(); sc.uitloggen()
                            noteer(1, soort, b, "uitloggen", "werkt", bewijs=sc.foto(1, "uitgelogd"))
                        except Exception as e:
                            noteer(1, soort, b, "uitloggen", "werkt niet", detail=type(e).__name__, bewijs=sc.foto(1, "uitlogfout"))
                        sc.sluit()
                        continue
                    if not a.alleen_taken:
                        run_soort(pw, url, soort, accounts[soort], b, uit, bestanden, bool(a.lokaal), None)
                    if a.taken:
                        run_taken(pw, url, soort, accounts[soort], b, uit, bestanden, json.loads(Path(a.taken).read_text())["taken"], a.beoordelaar, bool(a.lokaal), a.taak.split(",") if a.taak else None)
        if a.taken:
            noteer_mogelijkheden(json.loads(Path(a.taken).read_text())["mogelijkheden"])
    finally:
        if env:
            env["proc"].terminate()
    tel = schrijf(uit)
    sys.exit(1 if tel["werkt niet"] else 0)


if __name__ == "__main__":
    main()
