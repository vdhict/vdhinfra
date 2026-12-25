# tsk-2026-11-28-202: one-off measurement through the Open WebUI API on the two TEST models only.
# (1) adult test model: invented Word and PDF attachment, 6 turns each, count answers that use the attachment.
# (2) child test model: time to first token and total for a simple question.
# (3) child test model: long answer with a concrete subject: finish_reason and seconds.
# Prints only counts, booleans, seconds and fixed error types. Never answer text, token, password, ids or names.
# No chat_id is sent, so no chat is stored. Uploaded files are deleted. The signed-in account is in the adult test group
# only while part 1 runs (the attachment overlay acts per group); it is removed again if this run added it.
import io, json, os, signal, sys, time, urllib.error, urllib.request, uuid, zipfile

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
VOLWASSEN, KIND = "hermes-agent-profiel-test", "hermes-agent-profiel-test-kind"
GROEP = "owui-profiel-test"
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
SIMPEL = "Waarom is de lucht overdag blauw? Leg het kort uit."
LANG = ("Schrijf een uitgebreid verhaal van ongeveer 700 woorden over een vuurtorenwachter op een klein eiland die "
        "tijdens een storm een verdwaalde zeehond helpt.")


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


def meld(**v):
    print("METING " + json.dumps(v, sort_keys=True), flush=True)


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


def chat(token, model, messages, files=None):
    """One streamed completion. Returns (answer, finish_reason, seconds to first content, total seconds)."""
    if time.monotonic() - START > BUDGET:
        raise Fout("budget")
    body = {"model": model, "messages": messages, "stream": True}
    if files:
        body["files"] = files
    t0, eerste, stukken, reden, klaar = time.monotonic(), None, [], "none", False
    with open_url("POST", "/api/chat/completions", token, json.dumps(body).encode(), timeout=BEURT_S) as r:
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
                    f = c["finish_reason"]
                    reden = f if f in ("stop", "length", "tool_calls", "content_filter") else "other"
    if not stukken:
        raise Fout("empty_answer" if klaar else "no_stream")
    return "".join(stukken), reden, round(eerste, 1), round(time.monotonic() - t0, 1)


def gebruikt(antwoord, feit):
    return feit in antwoord.lower().replace(".", "")


def bijlage(token, soort_naam, naam, ctype, data, vragen):
    fid = None
    goed = gedaan = fouten = 0
    try:
        fid = upload(token, naam, ctype, data)
        berichten, tijden = [], []
        for nr, (vraag, feit) in enumerate(vragen, 1):
            berichten.append({"role": "user", "content": vraag})
            try:
                a, _, _, totaal = chat(token, VOLWASSEN, berichten, [{"type": "file", "id": fid}])
            except Exception as e:
                fouten += 1
                berichten.pop()
                meld(deel="bijlage", soort=soort_naam, beurt=nr, fout=soort(e))
                continue
            berichten.append({"role": "assistant", "content": a})
            gedaan += 1
            ok = gebruikt(a, feit)
            goed += ok
            meld(deel="bijlage", soort=soort_naam, beurt=nr, gebruikt=ok, seconden=totaal)
    except Exception as e:
        fouten += 1
        meld(deel="bijlage", soort=soort_naam, fout=soort(e))
    finally:
        if fid:
            try:
                call("DELETE", "/api/v1/files/" + fid, token)
                meld(deel="opruimen", soort=soort_naam, bestand_weg=True)
            except Exception as e:
                meld(deel="opruimen", soort=soort_naam, bestand_weg=False, fout=soort(e))
    meld(deel="bijlage_totaal", soort=soort_naam, antwoorden=gedaan, gebruikt=goed, fouten=fouten)


def deel_bijlagen(token, uid):
    groep = next((g["id"] for g in call("GET", "/api/v1/groups/", token) if g.get("name") == GROEP), None)
    if not groep:
        raise Fout("test_group_missing")
    lid = any(u.get("id") == uid for u in call("POST", f"/api/v1/groups/id/{groep}/users", token))
    try:
        if not lid:
            call("POST", f"/api/v1/groups/id/{groep}/users/add", token, {"user_ids": [uid]})
        bijlage(token, "word", "verzonnen-boot.docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document", docx(WORD_TEKST), WORD)
        bijlage(token, "pdf", "verzonnen-tuin.pdf", "application/pdf", pdf(PDF_TEKST), PDF)
    finally:
        if not lid:   # also after a half-finished add
            try:
                call("POST", f"/api/v1/groups/id/{groep}/users/remove", token, {"user_ids": [uid]})
                meld(deel="opruimen", groepslid_weg=True)
            except Exception as e:
                meld(deel="opruimen", groepslid_weg=False, fout=soort(e))


def deel_kind(token):
    for deel, vraag in (("kind_simpel", SIMPEL), ("kind_lang", LANG)):
        try:
            a, reden, eerste, totaal = chat(token, KIND, [{"role": "user", "content": vraag}])
            meld(deel=deel, klaar=reden == "stop", finish_reason=reden, eerste_token_s=eerste, totaal_s=totaal,
                 woorden=len(a.split()))
        except Exception as e:
            meld(deel=deel, klaar=False, fout=soort(e))


def main():
    def term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit("SIGTERM")   # BaseException: the finally blocks clean up

    signal.signal(signal.SIGTERM, term)
    try:
        token, uid = signin()
    except Exception as e:
        meld(deel="aanmelden", fout=soort(e))
        return 1
    rc = 0
    try:
        deel_kind(token)   # first: plain chat, no account change
        try:
            deel_bijlagen(token, uid)
        except Exception as e:
            rc = 1
            meld(deel="bijlagen", fout=soort(e))
    finally:
        try:
            call("GET", "/api/v1/auths/signout", token)
        except Exception:
            pass
    meld(deel="einde", seconden=round(time.monotonic() - START, 1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
