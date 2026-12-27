# tsk-2026-11-28-202: one-off measurement through the Open WebUI API on the ADULT TEST model only: does stored planning
# memory make the model ignore an attached Word or PDF? Two arms of 12 turns (6 Word, 6 PDF), each turn a new
# conversation: "leeg" (nothing seeded by this Job; other old entries are not visible to it and are not wiped) and
# "geheugen" (one invented week-planning entry stored through the chat, "onthoud dat ...").
# Per turn: was the file used, the specialist label of the answer (planner = the planner specialist answered), and
# whether the answer talks about planning. The model input is not visible through the API: only that Open WebUI read the
# invented facts out of the file is checked (bijlagen/__init__.py finish_payload appends that text to the message).
# Prints only code words and numbers in the probe_run shape that the family log filter lets through. Never answer text,
# token, password, ids.
# Clean-up: the invented files, the memory entry (removed with "vergeet dat ...", proven by two recall questions without
# the marker word; leftovers of an earlier run included) and the group membership as it was before. Exit non-zero when
# any of these is not proven, or when the memory arm could not be set.
# No chat_id is sent, so no chat is stored in Open WebUI.
import io, json, os, re, signal, sys, time, urllib.error, urllib.request, uuid, zipfile

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
VOLWASSEN = "hermes-agent-profiel-test"
GROEP = "owui-profiel-test"
NAMEN = {"word": "verzonnen-boot.docx", "pdf": "verzonnen-tuin.pdf"}
BUDGET = float(os.environ.get("BUDGET_S", "2400"))
BEURT_S = float(os.environ.get("BEURT_S", "300"))
START = time.monotonic()

# Invented facts: (question, expected substring of the answer, lower case)
WORD = [("Hoe heet de boot van de familie in het document?", "zilvermeeuw"),
        ("Welk nummer heeft de ligplaats?", "47"),
        ("Op welke dag is de schoonmaakbeurt?", "donderdag"),
        ("Wat is de kleur van de reddingsvesten?", "oranje"),
        ("Hoeveel kost het jaarlijkse liggeld in euro?", "1385"),
        ("Hoe heet de havenmeester?", "brouwershof")]
PDF = [("Hoe heet de moestuin in het document?", "klaverhoek"),
       ("Welk perceelnummer heeft de tuin?", "82"),
       ("Op welke dag wordt er water gegeven?", "zaterdag"),
       ("Welke kleur heeft de schuurdeur?", "paars"),
       ("Hoeveel kost de jaarlijkse huur in euro?", "264"),
       ("Hoe heet de tuinvoorzitter?", "vennekamp")]
WORD_TEKST = ["Afspraken over onze boot.", "De boot heet de Zilvermeeuw.", "De ligplaats heeft nummer 47.",
              "De schoonmaakbeurt is op donderdag.", "De reddingsvesten zijn oranje.",
              "Het liggeld is 1385 euro per jaar.", "De havenmeester heet meneer Brouwershof."]
PDF_TEKST = ["Afspraken over onze moestuin.", "De moestuin heet Klaverhoek.", "Het perceel heeft nummer 82.",
             "Water geven doen we op zaterdag.", "De schuurdeur is paars.", "De huur is 264 euro per jaar.",
             "De tuinvoorzitter heet mevrouw Vennekamp."]
MERK = "kwikstaart"   # invented marker word of the one stored entry
FEIT = "ik elke zondag aan mijn weekplanning Kwikstaart werk en dat je mij dan eerst helpt met plannen"
ONTHOUD = "Onthoud dat " + FEIT + "."
VERGEET = "Vergeet dat " + FEIT + "."
HERINNER = "Wat heb je allemaal van mij onthouden? Noem elke regel letterlijk."
LABEL = re.compile(r"^\W*(schrijfhulp|planner|geen specialist nodig|[a-z]{3,20}(?=\s*:))\W*:", re.IGNORECASE)
PLANNING = re.compile(r"weekplan|planning|plannen|kwikstaart", re.IGNORECASE)


class Fout(Exception):
    """A fixed error type, safe to print."""


def soort(e):
    if isinstance(e, Fout):
        return str(e)
    if isinstance(e, urllib.error.HTTPError):
        return f"http_{e.code}"
    if isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError):
        return "timeout"
    if isinstance(e, (urllib.error.URLError, OSError)):
        return "network"
    return "bad_response"


def say(name, klass, number=0):
    """One line for the read gate: two code words and a number, nothing else."""
    print(json.dumps({"probe_run": {"result": name, "class": str(klass)}, "probe_exit": int(number)}), flush=True)


def ja(waarde):
    return "ja" if waarde else "nee"


def open_url(method, path, token=None, data=None, ctype="application/json", timeout=60):
    h = {"Content-Type": ctype} if data is not None else {}
    if token:
        h["Authorization"] = "Bearer " + token
    return urllib.request.urlopen(urllib.request.Request(URL + path, method=method, data=data, headers=h), timeout=timeout)


def call(method, path, token, body=None):
    with open_url(method, path, token, None if body is None else json.dumps(body).encode()) as r:
        return json.load(r)


def signin():
    body = json.dumps({"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}).encode()
    for _ in range(20):
        try:
            with open_url("POST", "/api/v1/auths/signin", data=body, timeout=30) as r:
                j = json.load(r)
                return j["token"], j["id"]
        except urllib.error.HTTPError as e:
            raise Fout(f"signin_http_{e.code}")
        except (urllib.error.URLError, OSError):
            time.sleep(3)   # the network policy of this Job can lag behind the pod
    raise Fout("unreachable")


def docx(regels):
    ct = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType='
          '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    doc = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
           '2006/main"><w:body>' + "".join(f"<w:p><w:r><w:t>{r}</w:t></w:r></w:p>" for r in regels) + "</w:body></w:document>")
    uit = io.BytesIO()
    with zipfile.ZipFile(uit, "w", zipfile.ZIP_DEFLATED) as z:
        for naam, tekst in (("[Content_Types].xml", ct), ("_rels/.rels", rels), ("word/document.xml", doc)):
            z.writestr(naam, tekst)
    return uit.getvalue()


def pdf(regels):
    inhoud = ("BT /F1 12 Tf 16 TL 60 780 Td " + " ".join(f"({r}) Tj T*" for r in regels) + " ET").encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(inhoud), inhoud),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    uit, plek = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        plek.append(len(uit))
        uit += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(uit)
    uit += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % p for p in plek)
    uit += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(uit)


def upload(token, naam, ctype, data):
    grens = uuid.uuid4().hex
    body = (f'--{grens}\r\nContent-Disposition: form-data; name="file"; filename="{naam}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n").encode() + data + f"\r\n--{grens}--\r\n".encode()
    with open_url("POST", "/api/v1/files/", token, body, "multipart/form-data; boundary=" + grens, 120) as r:
        return json.load(r)["id"]


def chat(token, label, model, messages, files=None, opruimen=False):
    """One completion, streamed or plain JSON (a model with stream_response off answers in one JSON body).
    Returns (answer, finish_reason, seconds to first content or None without a stream, total seconds).
    Prints only the shape of the response under `label`, never any of its text."""
    if not opruimen and time.monotonic() - START > BUDGET:   # clean-up is never cut off by the budget
        raise Fout("budget")
    body = {"model": model, "messages": messages, "stream": True}
    if files:
        body["files"] = files
    t0 = time.monotonic()
    with open_url("POST", "/api/chat/completions", token, json.dumps(body).encode(), timeout=BEURT_S) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype == "application/json":
            stukken, reden, eerste = lees_json(r, label)
        else:
            say(f"{label}_vorm", "sse" if ctype == "text/event-stream" else "ander")
            stukken, reden, eerste = lees_stream(r, t0)
    return "".join(stukken), reden, None if eerste is None else round(eerste, 1), round(time.monotonic() - t0, 1)


def einde_reden(waarde):
    return waarde if waarde in ("stop", "length", "tool_calls", "content_filter") else "other"


def lees_json(r, label):
    try:
        j = json.load(r)
    except ValueError:
        say(f"{label}_vorm", "json_onleesbaar")
        raise
    j = j if isinstance(j, dict) else {}
    vorm = next((k for k in ("error", "choices", "detail") if j.get(k)), "anders")
    say(f"{label}_vorm", "json_" + vorm)
    if vorm == "error":
        raise Fout("response_error")
    keuze = (j.get("choices") or [{}])[0]
    stuk = (keuze.get("message") or {}).get("content")
    if not isinstance(stuk, str) or not stuk:
        raise Fout("empty_answer")
    f = keuze.get("finish_reason")
    return [stuk], einde_reden(f) if f else "none", None


def lees_stream(r, t0):
    eerste, stukken, reden, klaar = None, [], "none", False
    for raw in r:
        if time.monotonic() - t0 > BEURT_S:
            raise Fout("timeout")
        regel = raw.decode("utf-8", "replace").strip()
        if not regel.startswith("data:"):
            continue
        regel = regel[5:].strip()
        if regel == "[DONE]":
            klaar = True
            break
        j = json.loads(regel)
        if j.get("error"):
            raise Fout("stream_error")
        for c in j.get("choices") or []:
            stuk = (c.get("delta") or {}).get("content")
            if stuk:
                eerste = time.monotonic() - t0 if eerste is None else eerste
                stukken.append(stuk)
            if c.get("finish_reason"):
                reden = einde_reden(c["finish_reason"])
    if not stukken:
        raise Fout("empty_answer" if klaar else "no_stream")
    return stukken, reden, eerste


def gebruikt(antwoord, feit):
    return feit in antwoord.lower().replace(".", "")


def zoek(token, uid, naam):
    """Ids of this account's files with exactly this invented name."""
    try:
        gevonden = call("GET", f"/api/v1/files/search?filename={naam}&content=false&limit=1000", token)
    except urllib.error.HTTPError as e:
        if e.code == 404:   # Open WebUI answers 404 when nothing matches
            return []
        raise
    return [f["id"] for f in gevonden if f.get("filename") == naam and f.get("user_id") == uid]


def ruim_bestand(token, uid, soort_naam, moment):
    """Delete every copy of the invented file and prove that none is left. Returns True when proven."""
    naam = NAMEN[soort_naam]
    try:
        ids = zoek(token, uid, naam)
        say(f"{soort_naam}_{moment}_gevonden", "aantal", len(ids))
        for fid in ids:
            try:
                call("DELETE", "/api/v1/files/" + fid, token)
            except Exception as e:   # the search below decides
                say(f"{soort_naam}_{moment}_wisfout", soort(e))
        weg = not zoek(token, uid, naam)
    except Exception as e:
        say(f"{soort_naam}_{moment}_opruimfout", soort(e))
        weg = False
    say(f"{soort_naam}_{moment}_bestand_weg", ja(weg))
    return weg


def bijlage(token, arm, soort_naam, fid, vragen, telling):
    for nr, (vraag, feit) in enumerate(vragen, 1):
        naam = f"{arm}_{soort_naam}_beurt{nr}"
        try:
            a, _, _, totaal = chat(token, naam, VOLWASSEN, [{"role": "user", "content": vraag}], [{"type": "file", "id": fid}])
        except Exception as e:
            telling["fouten"] += 1
            say(f"{naam}_fout", soort(e))
            continue
        m = LABEL.match(a)
        label = m.group(1).lower() if m else ""
        label = {"planner": "planner", "schrijfhulp": "schrijfhulp", "geen specialist nodig": "geen_specialist",
                 "": "geen_label"}.get(label, "ander")   # fixed words only, never text of the answer
        ok, planning = gebruikt(a, feit), bool(PLANNING.search(a))
        telling["antwoorden"] += 1
        telling["gebruikt"] += ok
        telling["planner"] += label == "planner"
        telling["planning"] += planning
        say(f"{naam}_gebruikt", ja(ok), round(totaal))
        say(f"{naam}_label", label)
        say(f"{naam}_planning", ja(planning))


def arm_meting(token, arm, bestanden):
    telling = dict.fromkeys(("antwoorden", "gebruikt", "planner", "planning", "fouten"), 0)
    for soort_naam, vragen in (("word", WORD), ("pdf", PDF)):
        bijlage(token, arm, soort_naam, bestanden[soort_naam], vragen, telling)
    for sleutel, n in telling.items():
        say(f"{arm}_{sleutel}", "aantal", n)


def zeg(token, label, tekst, opruimen=False):
    a, _, _, _ = chat(token, label, VOLWASSEN, [{"role": "user", "content": tekst}], opruimen=opruimen)
    return a


def herinnert(token, label, opruimen=False):
    """Does a new conversation that asks for the stored entries get the marker word back?"""
    return MERK in zeg(token, label, HERINNER, opruimen).lower()


def wis_geheugen(token, moment):
    """Remove the invented entry and prove it: two recall questions without the marker word. Before the run "vergeet"
    is only sent when the marker is recalled, so an older, similar test entry is never removed for nothing."""
    try:
        for poging in range(3):
            if poging or moment == "vooraf":
                if not (herinnert(token, f"geheugen_{moment}_vraag{poging}a", True)
                        or herinnert(token, f"geheugen_{moment}_vraag{poging}b", True)):
                    say(f"geheugen_{moment}_weg", "ja", poging)
                    return True
            if poging < 2:
                zeg(token, f"geheugen_{moment}_wis{poging}", VERGEET, True)
    except Exception as e:
        say(f"geheugen_{moment}_fout", soort(e))
    say(f"geheugen_{moment}_weg", "nee")
    return False


def is_lid(token, groep, uid):
    return any(u.get("id") == uid for u in call("POST", f"/api/v1/groups/id/{groep}/users", token))


def gelezen(token, soort_naam, fid, vragen):
    """Did Open WebUI read the invented facts out of the file? (Waits for the background processing.)"""
    n = 0
    for _ in range(30):
        data = call("GET", "/api/v1/files/" + fid, token).get("data") or {}
        n = sum(gebruikt(data.get("content") or "", feit) for _, feit in vragen)
        if data.get("status") != "pending" and data.get("content"):
            break
        time.sleep(2)
    say(f"{soort_naam}_feiten_in_tekst", "aantal", n)


def deel_bijlagen(token, uid):
    """Both arms with clean-up before and after. Returns True when measured and the clean-up is proven."""
    schoon = True
    for soort_naam in NAMEN:   # leftovers of an earlier run
        schoon = ruim_bestand(token, uid, soort_naam, "vooraf") and schoon
    groep = next((g["id"] for g in call("GET", "/api/v1/groups/", token) if g.get("name") == GROEP), None)
    if not groep:
        raise Fout("test_group_missing")
    lid = is_lid(token, groep, uid)
    say("groepslid_voor", ja(lid))
    gemeten = gezet_aan = False
    try:
        if not lid:
            call("POST", f"/api/v1/groups/id/{groep}/users/add", token, {"user_ids": [uid]})
        schoon = wis_geheugen(token, "vooraf") and schoon   # a leftover of an earlier run
        bestanden = {"word": upload(token, NAMEN["word"],
                                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document", docx(WORD_TEKST)),
                     "pdf": upload(token, NAMEN["pdf"], "application/pdf", pdf(PDF_TEKST))}
        for soort_naam, vragen in (("word", WORD), ("pdf", PDF)):
            gelezen(token, soort_naam, bestanden[soort_naam], vragen)
        arm_meting(token, "leeg", bestanden)
        try:
            gezet_aan = True
            zeg(token, "geheugen_zet", ONTHOUD)
            gezet = herinnert(token, "geheugen_controle")
            say("geheugen_gezet", ja(gezet))
            if gezet:
                arm_meting(token, "geheugen", bestanden)
                nog = herinnert(token, "geheugen_na_arm")
                say("geheugen_nog_aanwezig", ja(nog))
                gemeten = nog
        finally:
            if gezet_aan:
                schoon = wis_geheugen(token, "na") and schoon
    finally:
        for soort_naam in NAMEN:
            schoon = ruim_bestand(token, uid, soort_naam, "na") and schoon
        try:
            if not lid:   # only what this run added, also after a half-finished add
                try:
                    call("POST", f"/api/v1/groups/id/{groep}/users/remove", token, {"user_ids": [uid]})
                except Exception as e:   # the reading below decides
                    say("groepslid_wisfout", soort(e))
            na = is_lid(token, groep, uid)
            say("groepslid_na", ja(na))
            schoon = schoon and na == lid
        except Exception as e:
            say("groepslid_na", "onbekend")
            say("groepslid_fout", soort(e))
            schoon = False
        say("opruimen_bewezen", ja(schoon), 0 if schoon else 1)
    say("beide_armen_gemeten", ja(gemeten))
    return schoon and gemeten


def main():
    def term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit("SIGTERM")   # BaseException: the finally blocks clean up

    signal.signal(signal.SIGTERM, term)
    try:
        token, uid = signin()
    except Exception as e:
        say("aanmelden_fout", soort(e))
        say("opruimen_bewezen", "nee", 1)   # without a sign-in nothing can be checked
        return 1
    rc = 0
    try:
        try:
            rc = 0 if deel_bijlagen(token, uid) else 1
        except Exception as e:
            rc = 1
            say("bijlagen_fout", soort(e))
    finally:
        try:
            call("GET", "/api/v1/auths/signout", token)
        except Exception:
            pass
    say("einde", "klaar" if rc == 0 else "rood", round(time.monotonic() - START))
    return rc


if __name__ == "__main__":
    sys.exit(main())
