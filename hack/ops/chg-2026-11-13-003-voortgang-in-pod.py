# chg-2026-11-13-003: install ONLY the gezin_voortgang filter (de18b68) on hermes-agent-profiel-1/2/3.
# Runs inside the open-webui pod (python3 - <mode>), stdin = JSON {"id","content","sha256","models"}.
# mode: snapshot | dry | apply | verify | rollback. Signs in with the pod's admin env; never prints token or password.
# Prints counts, ids and hash prefixes only. snapshot prints the 3 models' meta/access_grants as JSON (for a 0600 file).
import copy, hashlib, json, os, sys, urllib.error, urllib.request

MODE = sys.argv[1]
spec = json.load(sys.stdin)
FID, CONTENT, MODELS = spec["id"], spec["content"], spec["models"]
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
            return json.loads(x.read().decode() or "null")
    except urllib.error.HTTPError as e:
        if e.code in (401, 404) and method == "GET":
            return None
        raise SystemExit(f"API {e.code} {method} {path}: {e.read().decode(errors='replace')[:200]}")


tok = req("POST", "/api/v1/auths/signin",
          {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]})["token"]
def allmodels():
    return {m["id"]: m for m in (req("GET", "/api/v1/models/export", tok=tok) or []) + (req("GET", "/api/v1/models/base", tok=tok) or [])}


models = allmodels()
missing = [m for m in MODELS if m not in models]
assert not missing, f"models missing: {missing}"
KEEP = ("id", "name", "base_model_id", "params", "is_active")   # Argus C6: never send access_grants


def fn():
    lst = req("GET", "/api/v1/functions/", tok=tok) or []
    return req("GET", f"/api/v1/functions/id/{FID}", tok=tok) if any(x.get("id") == FID for x in lst) else None


def h(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:12]


others = [x.get("id") for x in (req("GET", "/api/v1/functions/", tok=tok) or []) if x.get("id") != FID]
print("other functions:", len(others))
if others:
    raise SystemExit("STOP: another Function exists (Argus C4)")

if MODE == "snapshot":
    print(json.dumps({m: {k: models[m].get(k) for k in KEEP + ("meta", "access_grants")} for m in MODELS}))
    sys.exit(0)

if MODE in ("dry", "apply"):
    f = fn()
    print("function exists:", bool(f))
    if MODE == "apply":
        body = {"id": FID, "name": "Gezin voortgang", "content": CONTENT, "meta": {"description": "Neutrale voortgang per model"}}
        if not f:
            f = req("POST", "/api/v1/functions/create", body, tok)
        elif f.get("content") != CONTENT:
            f = req("POST", f"/api/v1/functions/id/{FID}/update", body, tok)
        f = fn()
        if fn().get("is_active") is False:   # Argus C5: toggle flips, so only after reading False
            req("POST", f"/api/v1/functions/id/{FID}/toggle", tok=tok)
        if fn().get("is_global") is True:
            req("POST", f"/api/v1/functions/id/{FID}/toggle/global", tok=tok)
    for mid in MODELS:
        m = models[mid]
        meta = copy.deepcopy(m.get("meta") or {})
        ids = meta.get("filterIds") or []
        if FID in ids:
            print(mid, "already has filter"); continue
        meta["filterIds"] = ids + [FID]
        body = {k: m.get(k) for k in KEEP}; body["meta"] = meta
        print(mid, "update filterIds", len(ids), "->", len(meta["filterIds"]), "(dry)" if MODE == "dry" else "")
        if MODE == "apply":
            req("POST", "/api/v1/models/model/update", body, tok)

if MODE == "rollback":
    f = fn()
    if f and f.get("is_active") is True:   # Argus C8
        req("POST", f"/api/v1/functions/id/{FID}/toggle", tok=tok)
    for mid in MODELS:
        m = models[mid]
        meta = copy.deepcopy(m.get("meta") or {})
        if FID in (meta.get("filterIds") or []):
            meta["filterIds"] = [i for i in meta["filterIds"] if i != FID]
            body = {k: m.get(k) for k in KEEP}; body["meta"] = meta
            req("POST", "/api/v1/models/model/update", body, tok)
            print(mid, "filter removed")

# verify (always, after any mode except snapshot)
after = allmodels()
f = fn()
err = []
if MODE != "rollback":
    if not f or hashlib.sha256((f.get("content") or "").encode()).hexdigest() != spec["sha256"]:
        err.append("function missing or content differs")
    if not f or f.get("is_active") is not True or f.get("is_global") is not False:
        err.append("function not active or global")
for mid, m in after.items():
    has = FID in ((m.get("meta") or {}).get("filterIds") or [])
    want = (mid in MODELS) and MODE != "rollback"
    if has != want:
        err.append(f"filterIds {mid} has={has} want={want}")
for mid in MODELS:
    b, a = models[mid], after[mid]
    bm, am = copy.deepcopy(b.get("meta") or {}), copy.deepcopy(a.get("meta") or {})
    bm.pop("filterIds", None); am.pop("filterIds", None)
    same = {k: h(b.get(k)) == h(a.get(k)) for k in ("params", "access_grants", "base_model_id", "is_active")}
    same["meta_except_filterIds"] = h(bm) == h(am)
    same["stream_response"] = ((b.get("params") or {}).get("stream_response"), (a.get("params") or {}).get("stream_response"))
    print(mid, "unchanged:", same)
    if not all(v for k, v in same.items() if k != "stream_response"):
        err.append(f"{mid}: more than filterIds changed")
print("function:", {"exists": bool(f), "active": (f or {}).get("is_active"), "global": (f or {}).get("is_global"),
                    "sha": hashlib.sha256(((f or {}).get("content") or "").encode()).hexdigest()[:12]})
print("models with filter:", sorted(m for m, x in after.items() if FID in ((x.get("meta") or {}).get("filterIds") or [])))
print("VERIFY", "0 fouten" if not err else err)
try:
    req("GET", "/api/v1/auths/signout", tok=tok)   # Argus C3
except SystemExit:
    pass
