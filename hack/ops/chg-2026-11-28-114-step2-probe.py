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
        return 200, {"trace": False}, (r or {}).get("id")
    except urllib.error.HTTPError as e:
        b = e.read() or b""
        return e.code, {"trace": b"Traceback" in b or b'File "' in b or b"Error(" in b}, None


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
        if D.get("ronde") == 2:
            ole = base64.b64decode(fx["ole.bin"])
            code, det, fid = upload_detail(tok, "a.jpg", ole, "image/jpeg"); files += [fid] if fid else []
            ok(code == 400 and fid is None and not det["trace"], f"T7 OLE container as a.jpg refused cleanly: http={code} stored={fid is not None} trace={det['trace']}")
            jpg = photo_jpeg()
            code, det, fid = upload_detail(tok, "a.jpg", jpg[: len(jpg) // 2], "image/jpeg"); files += [fid] if fid else []
            ok(code == 400 and fid is None and not det["trace"], f"T8 truncated JPEG as a.jpg refused cleanly: http={code} stored={fid is not None} trace={det['trace']}")
            for tag, img in (("S1 sign photo (large text)", sign(False)), ("S2 sign photo (small rotated text)", sign(True))):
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
                ok(code != 500 and st != "timeout" and not det["trace"],
                   f"{tag}: http={code} status={st} reader={reader} canary_text={'kanariecel-7341' in ext} ({s:.0f}s) trace={det['trace']}")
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
