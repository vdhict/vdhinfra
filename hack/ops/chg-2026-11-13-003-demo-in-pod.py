# chg-2026-11-13-003 (demo step, Mack 082151, 365831d): update gezin_voortgang content (one extra key voortgang-demo)
# and create the voortgang-demo preset for Sander only (base household-chat, stream_response false, one user read grant,
# filterIds [gezin_voortgang]). Family models untouched. Runs inside the open-webui pod: python3 -c "<this>" <mode>
# stdin = JSON {"id","content","sha256","models","demo":{"id","naam"},"base","owner_email"}; owner_email is never printed.
# mode: dry | apply | verify | rollback (rollback = deactivate the demo model + restore function content given in
# spec["rollback_content"] if present). Prints ids, booleans and hash prefixes only. Admin creds from the pod env.
import copy, hashlib, json, os, sys, urllib.error, urllib.request

MODE = sys.argv[1]
spec = json.load(sys.stdin)
FID, CONTENT, FAM, DEMO, BASE = spec["id"], spec["content"], spec["models"], spec["demo"], spec["base"]
assert hashlib.sha256(CONTENT.encode()).hexdigest() == spec["sha256"], "content hash mismatch"
U = "http://127.0.0.1:8080"


def req(method, path, body=None, tok=None):
    h = {"Content-Type": "application/json"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    r = urllib.request.Request(U + path, method=method, headers=h,
                               data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(r, timeout=30) as x:
            raw = x.read().decode()
            try:
                return json.loads(raw or "null")
            except ValueError:
                return None
    except urllib.error.HTTPError as e:
        if e.code in (401, 404) and method == "GET":
            return None
        raise SystemExit(f"API {e.code} {method} {path}: {e.read().decode(errors='replace')[:200]}")


def sha(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:12]


tok = req("POST", "/api/v1/auths/signin",
          {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]})["token"]


def allmodels():
    return {m["id"]: m for m in (req("GET", "/api/v1/models/export", tok=tok) or []) + (req("GET", "/api/v1/models/base", tok=tok) or [])}


def fn():
    lst = req("GET", "/api/v1/functions/", tok=tok) or []
    return req("GET", f"/api/v1/functions/id/{FID}", tok=tok) if any(x.get("id") == FID for x in lst) else None


others = [x.get("id") for x in (req("GET", "/api/v1/functions/", tok=tok) or []) if x.get("id") != FID]
print("other functions:", len(others))
if others:
    raise SystemExit("STOP: another Function exists (Argus C4)")

users = req("GET", "/api/v1/users/all", tok=tok) or req("GET", "/api/v1/users/", tok=tok) or {}
users = users.get("users", users) if isinstance(users, dict) else users
match = [u for u in users if (u.get("email") or "").lower() == spec["owner_email"].lower()]
print("owner match:", len(match), "role:", match[0].get("role") if match else None)
assert len(match) == 1 and match[0].get("role") == "admin", "owner account not found exactly once as admin"
OWNER = match[0]["id"]
GRANT = [{"principal_type": "user", "principal_id": OWNER, "permission": "read"}]
before = allmodels()
fam_before = {m: {k: sha(before[m].get(k)) for k in ("meta", "params", "access_grants", "base_model_id", "is_active")} for m in FAM}

if MODE in ("dry", "apply"):
    f = fn()
    print("function content differs:", (f or {}).get("content") != CONTENT, "active:", (f or {}).get("is_active"))
    print("demo exists:", DEMO["id"] in before)
    if MODE == "apply":
        if f.get("content") != CONTENT:
            req("POST", f"/api/v1/functions/id/{FID}/update",
                {"id": FID, "name": "Gezin voortgang", "content": CONTENT, "meta": {"description": "Neutrale voortgang per model"}}, tok)
        if fn().get("is_active") is False:
            req("POST", f"/api/v1/functions/id/{FID}/toggle", tok=tok)
        if fn().get("is_global") is True:
            req("POST", f"/api/v1/functions/id/{FID}/toggle/global", tok=tok)
        if DEMO["id"] not in before:
            req("POST", "/api/v1/models/create", {
                "id": DEMO["id"], "name": DEMO["naam"], "base_model_id": BASE,
                "meta": {"description": "Demo van de voortgangsregel, alleen voor Sander", "filterIds": [FID]},
                "params": {"stream_response": False}, "access_grants": GRANT}, tok)

if MODE == "rollback":
    m = allmodels().get(DEMO["id"])
    if m and m.get("is_active") is not False:
        req("POST", f"/api/v1/models/model/toggle?id={DEMO['id']}", tok=tok)
    if spec.get("rollback_content"):
        req("POST", f"/api/v1/functions/id/{FID}/update",
            {"id": FID, "name": "Gezin voortgang", "content": spec["rollback_content"], "meta": {"description": "Neutrale voortgang per model"}}, tok)
    print("demo deactivated; function content restored:", bool(spec.get("rollback_content")))

after = allmodels()
f = fn()
err = []
if MODE in ("apply", "verify"):
    if not f or hashlib.sha256((f.get("content") or "").encode()).hexdigest() != spec["sha256"]:
        err.append("function content differs")
    if not f or f.get("is_active") is not True or f.get("is_global") is not False:
        err.append("function not active or global")
    d = after.get(DEMO["id"])
    if not d:
        err.append("demo model missing")
    else:
        g = d.get("access_grants") or []
        checks = {"base": d.get("base_model_id") == BASE,
                  "stream_false": (d.get("params") or {}).get("stream_response") is False,
                  "one_user_read_grant_owner": len(g) == 1 and g[0].get("principal_type") == "user" and g[0].get("permission") == "read" and g[0].get("principal_id") == OWNER,
                  "no_star": all(x.get("principal_id") != "*" for x in g),
                  "filterIds": (d.get("meta") or {}).get("filterIds") == [FID],
                  "active": d.get("is_active") is not False}
        print("demo:", checks)
        err += [f"demo {k}" for k, v in checks.items() if not v]
for m in FAM:
    now = {k: sha(after[m].get(k)) for k in ("meta", "params", "access_grants", "base_model_id", "is_active")}
    if now != fam_before[m]:
        err.append(f"{m} changed")
carry = sorted(m for m, x in after.items() if FID in ((x.get("meta") or {}).get("filterIds") or []))
print("models with filter:", carry)
want = sorted(FAM + ([DEMO["id"]] if MODE in ("apply", "verify") else ([DEMO["id"]] if DEMO["id"] in before else [])))
if MODE in ("apply", "verify") and carry != want:
    err.append("filter carriers differ")
print("function:", {"active": (f or {}).get("is_active"), "global": (f or {}).get("is_global"),
                    "sha": hashlib.sha256(((f or {}).get("content") or "").encode()).hexdigest()[:12]})
print("family models unchanged:", all(f"{m} changed" not in err for m in FAM))
print("VERIFY", "0 fouten" if not err else err)
