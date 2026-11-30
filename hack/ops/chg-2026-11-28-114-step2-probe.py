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
        body = req("GET", f"/api/v1/files/{fid}/content", tok=tok) if fid else b""
        body = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
        ok(code == 200 and "FOTO-BESCHRIJVING".encode() in body and not body.startswith(b"\x89PNG"),
           f"T6 synthetic photo without text described: http={code} marker={'FOTO-BESCHRIJVING'.encode() in body}")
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
