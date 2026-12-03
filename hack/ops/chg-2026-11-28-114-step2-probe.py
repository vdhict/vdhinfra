# chg-2026-11-28-114 step 2 canary probe (attachments line 439aa43, per-user switch). Runs INSIDE the open-webui pod, started by
# hack/ops/chg-2026-11-28-114-step2-run.py, which pipes one JSON document on stdin:
#   {"script": <this file>, "mode": "family"|"test", "group": "...", "token": "<test session or empty>", "fixtures": {name: b64}}
# Synthetic files only. Prints PASS/FAIL lines with counts/booleans/status codes only: never file or model text, never a token.
#
# family <owui-profiel-N>: a temporary local account canary-<rand>@acceptatie.invalid in that group, deleted at the end.
#   F1 file upload permission on
#   F2 xlsx contents named rekenblad.xls (application/vnd.ms-excel) -> processed "completed" = Open WebUI's own reader
#      (the hardened path refuses .xls, so "completed" proves the user is NOT on the new path)
#   F3 synthetic photo without text (shapes only) -> upload REFUSED (HTTP 400), nothing stored = not described
# test (session of the team test adult, owui-profiel-test):
#   T1 benign xlsx read (canary cell text present in the extracted content)
#   T2 benign pptx read (canary slide text present)
#   T3 entity-attack xlsx (Argus amp_4mb_d8.xlsx) REFUSED (HTTP 400 or status failed)
#   T4 OLE container as a.xls REFUSED; T5 xlsx contents as rekenblad.xls REFUSED (the new path is active for this user)
#   T6 synthetic photo without text DESCRIBED (stored text carries the FOTO-BESCHRIJVING marker)
# round 2 (ronde=2, a4fcc07): T7 OLE as a.jpg and T8 truncated JPEG refused cleanly (400, nothing stored, no stack trace);
#   T9 two synthetic sign photos: path recorded, a description must not carry the sign text; X1-X4 (Codex 4/5): xlsx as .doc,
#   xlsx as application/msword, broken zip header, broken PNG header -> reader + status recorded, red only on 500/hang/stack trace.
# round 3 (ronde=3, 569af71): X1/X2 must use the hardened reader; R1/R2 OLE as a.doc refused; synthetic photos (fixtures from
#   chg-2026-11-28-114-step2-fixtures.py, D['photos']) through the OCR gate: sign/plate/sweater DESCRIBED with 0 fixture words,
#   dense worksheet4 returned as OCR text, sparse worksheets + board recorded (Argus T5 finding, not red).
# round 6 (ronde=6, 35831e7 layout gate): board2 (scattered notes) and board3 (two columns) must be DESCRIBED with 0 fixture words; board1 recorded.
# round 4 (ronde=4, d528aa4): every worksheet must come back as OCR text; board recorded (expected OCR, Argus T2); R3 OLE without a name.
# The test user's own uploads are deleted with its own session at the end.
import io, json, os, secrets, sys, time, urllib.error, urllib.request, uuid, base64

D = globals()["D"]
MODE, GROUP = D["mode"], D["group"]
U = "http://127.0.0.1:8080"
fails = []


def ok(c, m):
    print(("PASS " if c else "FAIL ") + m, flush=True)
    if not c:
        fails.append(m)


def req(method, path, body=None, tok=None, raw=None, ctype="application/json", timeout=300):
    h = {}
    if tok:
        h["Authorization"] = "Bearer " + tok
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if data is not None:
        h["Content-Type"] = ctype
    with urllib.request.urlopen(urllib.request.Request(U + path, method=method, headers=h, data=data), timeout=timeout) as x:
        b = x.read()
        try:
            return json.loads(b or b"null")
        except ValueError:
            return b


def upload(tok, name, data, mime):
    """-> (http_code, file_id or None)."""
    bnd = uuid.uuid4().hex
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n").encode() \
        + data + f"\r\n--{bnd}--\r\n".encode()
    try:
        r = req("POST", "/api/v1/files/", tok=tok, raw=body, ctype="multipart/form-data; boundary=" + bnd, timeout=600)
        return 200, (r or {}).get("id")
    except urllib.error.HTTPError as e:
        return e.code, None


def ready(tok, fid, limit=300):
    t = time.time()
    while time.time() - t < limit:
        st = ((req("GET", f"/api/v1/files/{fid}", tok=tok) or {}).get("data") or {}).get("status")
        if st in ("completed", "failed"):
            return st, time.time() - t
        time.sleep(2)
    return "timeout", time.time() - t


def extracted(tok, fid):
    return (((req("GET", f"/api/v1/files/{fid}", tok=tok) or {}).get("data") or {}).get("content")) or ""


def photo_without_text():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (900, 600), (135, 190, 235)); d = ImageDraw.Draw(im)
    d.rectangle((0, 430, 900, 600), fill=(90, 160, 70))
    d.rectangle((420, 260, 470, 450), fill=(110, 75, 40))
    d.ellipse((330, 120, 560, 320), fill=(40, 120, 50))
    d.ellipse((700, 40, 800, 140), fill=(250, 220, 60))
    out = io.BytesIO(); im.save(out, format="PNG"); return out.getvalue()


def xlsx(cell):
    import openpyxl
    wb = openpyxl.Workbook(); wb.active.append(["Synthetisch", cell]); wb.active.append([1, 2])
    out = io.BytesIO(); wb.save(out); return out.getvalue()


def pptx(text):
    import pptx as p
    prs = p.Presentation(); s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = text
    out = io.BytesIO(); prs.save(out); return out.getvalue()


SIGN_WORDS = (b"kanariedorp", b"kanarie", b"dorp")   # invented place name on the synthetic sign; never printed


def upload_detail(tok, name, data, mime):
    """-> (http_code, {"trace": bool}, file_id or None). Reads the error body only to flag a stack trace."""
    bnd = uuid.uuid4().hex
    body = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n").encode() \
        + data + f"\r\n--{bnd}--\r\n".encode()
    try:
        r = req("POST", "/api/v1/files/", tok=tok, raw=body, ctype="multipart/form-data; boundary=" + bnd, timeout=600)
        return 200, {"trace": False, "detail": ""}, (r or {}).get("id")
    except urllib.error.HTTPError as e:
        b = e.read() or b""
        try:
            detail = json.loads(b).get("detail") or ""
        except Exception:
            detail = ""
        return e.code, {"trace": b"Traceback" in b or b'File "' in b or b"Error(" in b, "detail": detail}, None


def content(tok, fid):
    if not fid:
        return b""
    body = req("GET", f"/api/v1/files/{fid}/content", tok=tok)
    return body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()


def photo_png_bytes():
    return photo_without_text()


def photo_jpeg():
    from PIL import Image
    out = io.BytesIO(); Image.open(io.BytesIO(photo_without_text())).convert("RGB").save(out, format="JPEG", quality=90); return out.getvalue()


def sign(small):
    """Synthetic place-name sign (shape as Mack's p4 'plaatsbord'), invented name. small=True: small, rotated, low-contrast text."""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (800, 600), (150, 190, 230)); d = ImageDraw.Draw(im)
    d.rectangle((390, 380, 410, 600), fill=(90, 90, 90))
    if not small:
        d.rectangle((60, 200, 740, 380), fill=(255, 255, 255), outline=(0, 0, 0), width=8)
        d.text((100, 250), "Kanariedorp", fill=(0, 0, 0), font=ImageFont.load_default(size=90))
        out = io.BytesIO(); im.save(out, "PNG"); return out.getvalue()
    bord = Image.new("RGB", (300, 80), (235, 235, 225)); b = ImageDraw.Draw(bord)
    b.rectangle((0, 0, 299, 79), outline=(60, 60, 60), width=4)
    b.text((20, 22), "Kanariedorp", fill=(120, 120, 120), font=ImageFont.load_default(size=30))
    bord = bord.rotate(17, expand=True, fillcolor=(150, 190, 230))
    im.paste(bord, (250, 230))
    out = io.BytesIO(); im.save(out, "PNG"); return out.getvalue()


def r3(tok, fx, files):
    """Round 3 (569af71, Argus T2/T4/T5): OLE as .doc refused; synthetic photos through the OCR gate. A photo-like fixture (sign,
    plate, sweater) must be DESCRIBED and its description may carry none of the fixture's own words (any case, plate in any form);
    the dense worksheet must come back as OCR text; the sparse worksheets and the board are recorded (T5 finding, not red)."""
    import re
    ole = base64.b64decode(fx["ole.bin"])
    cases = [("R1 OLE container as a.doc (msword)", "a.doc", "application/msword"),
             ("R2 OLE container as a.doc (octet-stream)", "a.doc", "application/octet-stream")]
    if D.get("ronde", 1) >= 4:
        cases.append(("R3 OLE container without a name", "", "application/octet-stream"))
    for tag, name, mime in cases:
        code, det, fid = upload_detail(tok, name, ole, mime); files += [fid] if fid else []
        st, _ = ready(tok, fid, limit=240) if fid else ("none", 0)
        ext = extracted(tok, fid) if fid and st == "completed" else ""
        ok(code != 500 and not det["trace"] and (code == 400 or st == "failed") and not ext,
           f"{tag} refused: http={code} status={st} text_reached_chat={bool(ext)} trace={det['trace']}")
    for fid_name, m in sorted(D["photos"].items()):
        data = base64.b64decode(m["png"])
        t0 = time.time()
        code, det, fid = upload_detail(tok, "foto.png", data, "image/png"); files += [fid] if fid else []
        body = content(tok, fid).decode("utf-8", "replace").lower()
        described = "foto-beschrijving" in body
        path = "described" if described else ("transcribed" if code == 200 else "refused")
        flat = re.sub(r"[\s.\-\u2010-\u2015\uff0d\u00a0]", "", body)
        found = [w for w in m["words"] if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", body) or (len(w) >= 6 and w.isalnum() and any(ch.isdigit() for ch in w) and w in flat)]
        try:   # the worker's own scrub stop list (core.STOPWOORDEN): common function words a description may use; never counted as a leak
            sys.path.insert(0, "/app/backend")
            from service.studiemateriaal.core import STOPWOORDEN as STOP
        except Exception:
            STOP = set()
        stop_hits = sum(1 for w in found if w in STOP)
        hits = len(found) - stop_hits
        n_lines = len([l for l in body.splitlines() if l.strip()]); n_words = len(re.findall(r"\w{2,}", body))
        kind = m["kind"]
        if kind in ("sign", "plate", "sweater") or (fid_name in ("board2", "board3") and D.get("ronde", 1) >= 6):   # round 6: real boards fail the layout gate
            good = code == 200 and described and hits == 0
        elif fid_name == "worksheet4" or (kind == "worksheet" and D.get("ronde", 1) >= 4):   # round 4 (d528aa4, T5 20 words): all worksheets OCR
            good = code == 200 and not described and hits + stop_hits >= 5
        else:
            good = code in (200, 400) and not det["trace"] and not (described and hits)
        ok(good and not det["trace"], f"P {fid_name} kind={kind}: http={code} path={path} fixture_words_in_text={hits}/{len(m['words'])} stopword_hits={stop_hits} "
                                      f"stored_lines={n_lines} stored_words={n_words} ({time.time() - t0:.0f}s) trace={det['trace']}")


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def docx(text):
    """Minimal valid .docx (zip with content types, rels and one paragraph), stdlib only."""
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:body><w:p><w:r><w:t>Synthetische notitie %s</w:t></w:r></w:p></w:body></w:document>' % text)
    return out.getvalue()


def page_png(text):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1000, 360), "white"); d = ImageDraw.Draw(im)
    for i, line in enumerate(text.split("\n")):
        d.text((40, 60 + 40 * i), line, fill="black")
    out = io.BytesIO(); im.save(out, format="PNG"); return out.getvalue()


OLE_NAMES = ["a.doc", "a.xls", "a.dat", "", "a.jpg", "a.msg", "A.DOC", "a.png.doc"]


def oud_office_zin():
    """The exact refusal sentence for old Office (t6), read from the overlay running in this pod; never printed."""
    try:
        sys.path.insert(0, "/app/backend")
        from service.owui_bijlagen import MELDINGEN
        return MELDINGEN.get("oud_office") or None
    except Exception:
        return None


def refused(tok, name, data, mime):
    code, fid = upload(tok, name, data, mime)
    if fid:
        st, _ = ready(tok, fid)
        return st == "failed", f"http={code} status={st}", fid
    return code == 400, f"http={code}", None


XLS = "application/vnd.ms-excel"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

if MODE == "family":
    admin = req("POST", "/api/v1/auths/signin", {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]})["token"]
    email = f"canary-{secrets.token_hex(4)}@acceptatie.invalid"
    uid, files = None, []
    try:
        pw = secrets.token_urlsafe(24)
        uid = req("POST", "/api/v1/auths/add", {"name": "Step2 canary", "email": email, "password": pw, "role": "user"}, admin)["id"]
        gid = [g["id"] for g in req("GET", "/api/v1/groups/", tok=admin) if g["name"] == GROUP][0]
        req("POST", f"/api/v1/groups/id/{gid}/users/add", {"user_ids": [uid]}, admin)
        tok = req("POST", "/api/v1/auths/signin", {"email": email, "password": pw})["token"]
        pw = None
        perms = req("GET", "/api/v1/users/permissions", tok=tok) or {}
        ok(((perms.get("chat") or {}).get("file_upload")) is True, f"F1 {GROUP} file upload permission on")
        code, fid = upload(tok, "rekenblad.xls", xlsx("kanariecel-7341"), XLS)
        if fid:
            files.append(fid)
        st, s = ready(tok, fid) if fid else ("none", 0)
        ok(code == 200 and st == "completed", f"F2 {GROUP} xlsx-as-.xls via Open WebUI's own reader: http={code} status={st} ({s:.0f}s)")
        code, fid = upload(tok, "foto.png", photo_without_text(), "image/png")
        if fid:
            files.append(fid)
        ok(code == 400 and fid is None, f"F3 {GROUP} photo without text refused, not described: http={code} stored={fid is not None}")
        if D.get("ronde", 1) >= 5:   # 09db55d: benign uploads unchanged; OLE refused at upload for ALL family users (Argus T5 change line)
            code, fid = upload(tok, "notitie.docx", docx("kanarienotitie-2219"), DOCX)
            if fid:
                files.append(fid)
            st, s = ready(tok, fid) if fid else ("none", 0)
            ok(code == 200 and st == "completed", f"F4 {GROUP} small benign .docx uploads and is read: http={code} status={st} ({s:.0f}s)")
            code, fid = upload(tok, "boekpagina.png", page_png("Synthetische boekpagina\nHet Wad is een getijdengebied."), "image/png")
            if fid:
                files.append(fid)
            ok(code == 200 and fid is not None, f"F5 {GROUP} PNG with text uploads (transcribed): http={code} stored={fid is not None}")
            code, det, fid = upload_detail(tok, "oud.doc", base64.b64decode(D["fixtures"]["ole.bin"]), "application/msword")
            if fid:
                files.append(fid)
            zin = oud_office_zin() if D.get("ronde", 1) >= 7 else None
            same = (det.get("detail") == zin) if zin else None
            ok(code == 400 and fid is None and not det["trace"] and same is not False,
               f"F6 {GROUP} OLE as oud.doc refused at upload: http={code} stored={fid is not None}" + (f" oud_office_sentence={same}" if zin else ""))
    except Exception as e:
        ok(False, "run aborted: " + type(e).__name__ + (f" {e.code}" if isinstance(e, urllib.error.HTTPError) else ""))
    finally:
        for fid in files:
            try:
                req("DELETE", f"/api/v1/files/{fid}", tok=admin)
            except Exception:
                pass
        if uid:
            try:
                req("DELETE", f"/api/v1/users/{uid}", tok=admin)
            except Exception:
                pass
        left = [x for x in (req("GET", "/api/v1/users/all", tok=admin) or {}).get("users", []) if x.get("email") == email]
        ok(not left, "synthetic account deleted")

elif MODE == "test":
    tok = D["token"]; D["token"] = None
    files = []
    try:
        me = req("GET", "/api/v1/auths/", tok=tok) or {}
        ok(me.get("email") == "teamtest-v@teamtest.invalid", "T0 session is the team test adult")
        code, fid = upload(tok, "rekenblad.xlsx", xlsx("kanariecel-7341"), XLSX); files += [fid] if fid else []
        st, s = ready(tok, fid) if fid else ("none", 0)
        ok(st == "completed" and "kanariecel-7341" in extracted(tok, fid), f"T1 benign xlsx read: http={code} status={st} ({s:.0f}s)")
        code, fid = upload(tok, "dia.pptx", pptx("kanariedia-5182"), PPTX); files += [fid] if fid else []
        st, s = ready(tok, fid) if fid else ("none", 0)
        ok(st == "completed" and "kanariedia-5182" in extracted(tok, fid), f"T2 benign pptx read: http={code} status={st} ({s:.0f}s)")
        fx = D["fixtures"]
        r, m, fid = refused(tok, "amp_4mb_d8.xlsx", base64.b64decode(fx["amp_4mb_d8.xlsx"]), XLSX); files += [fid] if fid else []
        ok(r, f"T3 entity-attack xlsx refused: {m}")
        r, m, fid = refused(tok, "a.xls", base64.b64decode(fx["ole.bin"]), XLS); files += [fid] if fid else []
        ok(r, f"T4 OLE container as a.xls refused: {m}")
        r, m, fid = refused(tok, "rekenblad.xls", xlsx("kanariecel-7341"), XLS); files += [fid] if fid else []
        ok(r, f"T5 xlsx-as-.xls refused on the new path: {m}")
        code, fid = upload(tok, "foto.png", photo_without_text(), "image/png"); files += [fid] if fid else []
        body = content(tok, fid)
        ok(code == 200 and "FOTO-BESCHRIJVING".encode() in body and not body.startswith(b"\x89PNG"),
           f"T6 synthetic photo without text described: http={code} marker={'FOTO-BESCHRIJVING'.encode() in body}")
        if D.get("ronde", 1) >= 2:
            ole = base64.b64decode(fx["ole.bin"])
            code, det, fid = upload_detail(tok, "a.jpg", ole, "image/jpeg"); files += [fid] if fid else []
            ok(code == 400 and fid is None and not det["trace"], f"T7 OLE container as a.jpg refused cleanly: http={code} stored={fid is not None} trace={det['trace']}")
            jpg = photo_jpeg()
            code, det, fid = upload_detail(tok, "a.jpg", jpg[: len(jpg) // 2], "image/jpeg"); files += [fid] if fid else []
            ok(code == 400 and fid is None and not det["trace"], f"T8 truncated JPEG as a.jpg refused cleanly: http={code} stored={fid is not None} trace={det['trace']}")
            for tag, img in ((("S1 sign photo (large text)", sign(False)), ("S2 sign photo (small rotated text)", sign(True))) if D.get("ronde") == 2 else ()):
                code, det, fid = upload_detail(tok, "bord.png", img, "image/png"); files += [fid] if fid else []
                body = content(tok, fid).lower()
                described = b"foto-beschrijving" in body
                leaked = any(w in body for w in SIGN_WORDS)
                path = "described" if described else ("transcribed" if code == 200 else "refused")
                ok(code in (200, 400) and not det["trace"] and not (described and leaked),
                   f"T9 {tag}: http={code} path={path} sign_text_in_description={described and leaked} sign_text_in_transcription={(not described) and leaked} trace={det['trace']}")
            # Codex 4/5 on 43093b9: record reader + status; red only on 500 / hang / stack trace.
            for tag, name, data, mime in (
                    ("X1 benign xlsx named a.doc (xlsx type)", "a.doc", xlsx("kanariecel-7341"), XLSX),
                    ("X2 benign xlsx sent as application/msword", "rekenblad.xlsx", xlsx("kanariecel-7341"), "application/msword"),
                    ("X3 xlsx with a broken zip header", "rekenblad.xlsx", b"PK\x03\x04" + b"\x00" * 26 + xlsx("kanariecel-7341")[30:], XLSX),
                    ("X4 png with a broken header", "foto.png", b"\x89PNX\r\n\x1a\n" + photo_png_bytes()[8:], "image/png")):
                code, det, fid = upload_detail(tok, name, data, mime); files += [fid] if fid else []
                st, s = ready(tok, fid, limit=240) if fid else ("none", 0)
                ext = extracted(tok, fid) if fid and st == "completed" else ""
                reader = ("hardened" if ext.startswith("Blad: ") and "kanariecel-7341" in ext else
                          "owui-own" if ext else ("refused" if st in ("failed", "none") else st))
                strict = D.get("ronde", 1) >= 3 and tag[:2] in ("X1", "X2")   # Argus T2 (569af71): content decides -> hardened reader
                ok(code != 500 and st != "timeout" and not det["trace"] and (reader == "hardened" or not strict),
                   f"{tag}: http={code} status={st} reader={reader} canary_text={'kanariecel-7341' in ext} ({s:.0f}s) trace={det['trace']}")
        if D.get("ronde", 1) >= 3:
            r3(tok, fx, files)
        if D.get("ronde", 1) >= 5:   # 09db55d F3: OLE under 8 names x 2 payloads refused AT UPLOAD; benign PNG + .docx still upload
            ole_full = base64.b64decode(fx["ole.bin"]); ole_magic = bytes.fromhex("D0CF11E0A1B11AE1")
            n_ok = 0; n_all = 0
            for payload_tag, payload in (("ole.bin", ole_full), ("magic8", ole_magic)):
                for name in OLE_NAMES:
                    code, det, fid = upload_detail(tok, name, payload, "application/octet-stream"); files += [fid] if fid else []
                    n_all += 1; good = code == 400 and fid is None and not det["trace"]; n_ok += good
                    if not good:
                        ok(False, f"O {payload_tag} name#{OLE_NAMES.index(name)}: http={code} stored={fid is not None} trace={det['trace']}")
            ok(n_ok == n_all, f"O1 OLE refused at upload under 8 names x 2 payloads: {n_ok}/{n_all}")
            if D.get("ronde", 1) >= 7:   # t6: the refusal carries the oud_office sentence
                zin = oud_office_zin()
                code, det, fid = upload_detail(tok, "a.doc", ole_full, "application/msword"); files += [fid] if fid else []
                ok(zin is not None and code == 400 and det.get("detail") == zin, f"O4 OLE as a.doc -> 400 with the oud_office sentence: http={code} sentence={det.get('detail') == zin}")
            code, fid = upload(tok, "notitie.docx", docx("kanarienotitie-2219"), DOCX); files += [fid] if fid else []
            st, s = ready(tok, fid) if fid else ("none", 0)
            ok(code == 200 and st == "completed", f"O2 small benign .docx still uploads and is read: http={code} status={st}")
            code, fid = upload(tok, "boekpagina.png", page_png("Synthetische boekpagina\nHet Wad is een getijdengebied."), "image/png"); files += [fid] if fid else []
            ok(code == 200 and fid is not None, f"O3 PNG with text still uploads: http={code} stored={fid is not None}")
    except Exception as e:
        ok(False, "run aborted: " + type(e).__name__ + (f" {e.code}" if isinstance(e, urllib.error.HTTPError) else ""))
    finally:
        gone = 0
        for fid in files:
            try:
                req("DELETE", f"/api/v1/files/{fid}", tok=tok); gone += 1
            except Exception:
                pass
        ok(gone == len(files), f"test uploads deleted {gone}/{len(files)}")
        tok = None
else:
    ok(False, "unknown mode")

print("RESULT", MODE, GROUP, "GREEN" if not fails else "RED", flush=True)
sys.exit(1 if fails else 0)
