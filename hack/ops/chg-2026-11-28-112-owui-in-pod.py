# chg-2026-11-28-112 (tsk-2026-11-28-202): Open WebUI records for the two team test profiles (design ev 61 §1b).
# Runs inside the open-webui pod: kubectl exec -i ... -- python3 -I -B -c "<this>" <mode> < spec.json
# stdin = JSON {
#   "fam": ["hermes-agent-profiel-1", ..-2, ..-3],                       family models that must stay byte-identical
#   "profiles": [{"model_id", "naam", "group", "template_group", "template_model", "conn_url", "conn_key",
#                 "system", "system_sha256"}, ...],                        conn_key piped from family-ai-teamtest-*-tokens
#   "showcase": {"<exact test group>": {"features": {...}}},             per-group permission overrides, TEST groups only
#   "functions": [{"fid", "content", "sha256", "rollback_content", "rollback_sha256"}]   Mack's sources (optional)
# }
# Keys and system texts are never printed. Output: ids, booleans, counts, hash prefixes.
# mode: dry | apply | verify | rollback
#   apply   : test groups (template permissions + showcase), connections appended at the end (positions 0..4 untouched),
#             test models (template meta allow-list + actionIds/filterIds of the template + Mack's neutralised system
#             prompt, Argus C5), exactly one read grant each = its own test group; function updates if given.
#   rollback: test models deleted, test groups deleted, test connections removed, functions back to rollback content,
#             Open WebUI users with an @teamtest.invalid email deleted (team data only).
# Every mode ends with the static isolation checks (Argus C1-C3) and prints VERIFY.
import copy, hashlib, json, os, sqlite3, sys, urllib.error, urllib.request

MODE = sys.argv[1]
assert MODE in ("dry", "apply", "verify", "rollback"), MODE
spec = json.load(sys.stdin)
FAM, PROFILES, SHOW, FUNCS = spec["fam"], spec["profiles"], spec.get("showcase") or {}, spec.get("functions") or []
assert set(SHOW) <= {"owui-profiel-test", "owui-profiel-test-kind"}, "showcase names a non-test group"
for p in PROFILES:
    assert len(p["conn_key"]) == 48 and p["conn_key"].isalnum(), "gateway key has the wrong shape"
    assert hashlib.sha256(p["system"].encode()).hexdigest() == p["system_sha256"], "system prompt hash mismatch"
    # chg-2026-11-28-114 (Argus answer 8): exact pairs only, never a prefix
    assert (p["model_id"], p["group"]) in (("hermes-agent-profiel-test", "owui-profiel-test"),
                                           ("hermes-agent-profiel-test-kind", "owui-profiel-test-kind")), "not a test pair"
for f in FUNCS:
    assert hashlib.sha256(f["content"].encode()).hexdigest() == f["sha256"], "function hash mismatch"
    assert hashlib.sha256(f["rollback_content"].encode()).hexdigest() == f["rollback_sha256"], "rollback hash mismatch"
U = "http://127.0.0.1:8080"
# chg-2026-11-28-114 (C5): no suggestion_prompts / profile_image_url / tags from a family model (they can carry
# family text or an avatar); capabilities + the action/filter ids (maak_document, gezin_voortgang) only.
META_ALLOW = ("capabilities", "actionIds", "filterIds")
KEYS = ("meta", "params", "access_grants", "base_model_id", "is_active", "name")
TEST_IDS = {p["model_id"] for p in PROFILES}
TEST_URLS = [p["conn_url"] for p in PROFILES]
TEST_GROUPS = {p["group"] for p in PROFILES}


def req(method, path, body=None, tok=None):
    h = {"Content-Type": "application/json"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    r = urllib.request.Request(U + path, method=method, headers=h,
                               data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            raw = x.read().decode()
            try:
                return json.loads(raw or "null")
            except ValueError:
                return None
    except urllib.error.HTTPError as e:
        if e.code in (401, 404) and method == "GET":
            return None
        raise SystemExit(f"API {e.code} {method} {path.split('?')[0]}")


def h(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()[:12]


def merge(base, over):
    out = copy.deepcopy(base or {})
    for k, v in (over or {}).items():
        out[k] = merge(out.get(k), v) if isinstance(v, dict) else v
    return out


# chg-2026-11-28-114: no signin (that would mint a JWT_EXPIRES_IN = 90 d admin token). The service admin's token is minted
# here with Open WebUI's own create_token(), expires_delta 30 min (pattern hack/ops/chg-2026-10-20-010-go-session.sh);
# it lives only in this process.
def _admin_token():
    from datetime import timedelta
    sys.path.insert(0, "/app/backend")
    c = sqlite3.connect("file:/app/backend/data/webui.db?mode=ro", uri=True)
    rows = c.execute("select id, role from user where email = ?", (os.environ.get("WEBUI_ADMIN_EMAIL", "").strip(),)).fetchall()
    c.close()
    if not (len(rows) == 1 and rows[0][1] == "admin"):
        raise SystemExit("service admin not found or not admin")
    from open_webui.utils.auth import create_token
    return create_token({"id": rows[0][0]}, expires_delta=timedelta(minutes=30))


tok = _admin_token()


def allmodels():
    return {m["id"]: m for m in (req("GET", "/api/v1/models/export", tok=tok) or []) + (req("GET", "/api/v1/models/base", tok=tok) or [])}


def groups():
    return {g["name"]: g for g in (req("GET", "/api/v1/groups/", tok=tok) or [])}


def conf():
    return req("GET", "/openai/config", tok=tok)


def fn(fid):
    return req("GET", f"/api/v1/functions/id/{fid}", tok=tok)


def test_users():
    us = req("GET", "/api/v1/users/all", tok=tok) or {}
    us = us.get("users", us) if isinstance(us, dict) else us
    # chg-2026-11-28-114 (Argus answer 8): the exact two addresses, never a suffix
    return [u for u in us if (u.get("email") or "") in ("teamtest-v@teamtest.invalid", "teamtest-k@teamtest.invalid")]


def fam_conn(c, n):
    cfg = c.get("OPENAI_API_CONFIGS") or {}
    return (list(c["OPENAI_API_BASE_URLS"][:n]), h(list(c["OPENAI_API_KEYS"][:n])), h({str(i): cfg.get(str(i)) for i in range(n)}))


before = allmodels()
c0 = conf()
N_FAM = len([u for u in c0["OPENAI_API_BASE_URLS"] if u not in TEST_URLS])   # 5 today: p1, p2, p3, Studio, p4
assert c0["OPENAI_API_BASE_URLS"][:N_FAM] == [u for u in c0["OPENAI_API_BASE_URLS"] if u not in TEST_URLS], \
    "a test connection sits before a family connection"
conn_before = fam_conn(c0, N_FAM)
fam_ids = [m for m in before if m not in TEST_IDS]
fam_before = {m: {k: h(before[m].get(k)) for k in KEYS} for m in fam_ids}
print("family connections:", N_FAM, "family/other models:", len(fam_ids), "test models present:", sorted(TEST_IDS & set(before)))
assert all(m in before for m in FAM), "a family model is missing"

if MODE in ("dry", "apply"):
    g, c = groups(), conf()
    for p in PROFILES:
        print(p["model_id"], "| group exists:", p["group"] in g, "| template group:", p["template_group"] in g,
              "| template model:", p["template_model"] in before, "| connection present:", p["conn_url"] in c["OPENAI_API_BASE_URLS"])
    if MODE == "apply":
        for f in FUNCS:
            if (fn(f["fid"]) or {}).get("content") != f["content"]:
                cur = fn(f["fid"])
                req("POST", f"/api/v1/functions/id/{f['fid']}/update",
                    {"id": f["fid"], "name": cur["name"], "content": f["content"], "meta": cur.get("meta") or {}}, tok)
        for p in PROFILES:
            # 1. connection appended at the end, never reordered
            c = conf()
            urls, keys = list(c["OPENAI_API_BASE_URLS"]), list(c["OPENAI_API_KEYS"])
            keys += [""] * (len(urls) - len(keys))
            if p["conn_url"] in urls:
                keys[urls.index(p["conn_url"])] = p["conn_key"]
            else:
                assert str(len(urls)) not in (c.get("OPENAI_API_CONFIGS") or {}), "stale per-connection config at the new index"
                urls.append(p["conn_url"]); keys.append(p["conn_key"])
            if (urls, keys) != (c["OPENAI_API_BASE_URLS"], c["OPENAI_API_KEYS"]):
                req("POST", "/openai/config/update", {"ENABLE_OPENAI_API": c.get("ENABLE_OPENAI_API"), "OPENAI_API_BASE_URLS": urls,
                                                       "OPENAI_API_KEYS": keys, "OPENAI_API_CONFIGS": c.get("OPENAI_API_CONFIGS") or {}}, tok)
            # 2. group: template permissions + showcase overrides; members come from the OIDC claim at first login
            g = groups()
            perms = merge(g[p["template_group"]].get("permissions"), SHOW.get(p["group"]) or {})
            if p["group"] not in g:
                req("POST", "/api/v1/groups/create", {"name": p["group"], "description": "Team test (chg-2026-11-28-112)",
                                                      "permissions": perms, "data": copy.deepcopy(g[p["template_group"]].get("data"))}, tok)
            elif h(g[p["group"]].get("permissions")) != h(perms):
                gg = g[p["group"]]
                req("POST", f"/api/v1/groups/id/{gg['id']}/update", {"name": gg["name"], "description": gg.get("description") or "",
                                                                      "permissions": perms}, tok)
            gid = groups()[p["group"]]["id"]
            # 3. model: allow-listed template meta, Mack's neutralised system prompt, one read grant = own group
            if p["model_id"] not in allmodels():
                src = before[p["template_model"]]
                sm = src.get("meta") or {}
                assert not any(sm.get(k) for k in ("knowledge", "toolIds", "skillIds")), "template carries resource references"
                meta = {k: copy.deepcopy(sm[k]) for k in META_ALLOW if k in sm}
                meta["description"] = "Team test (chg-2026-11-28-114)"
                params = {k: v for k, v in (src.get("params") or {}).items() if k in ("function_calling", "stream_response")}
                params["system"] = p["system"]
                req("POST", "/api/v1/models/create", {
                    "id": p["model_id"], "name": p["naam"], "base_model_id": None, "meta": meta, "params": params,
                    "access_grants": [{"principal_type": "group", "principal_id": gid, "permission": "read"}]}, tok)

if MODE == "rollback":
    for p in PROFILES:
        if p["model_id"] in allmodels():
            req("POST", "/api/v1/models/model/delete", {"id": p["model_id"]}, tok)
    for u in test_users():
        req("DELETE", f"/api/v1/users/{u['id']}", tok=tok)
    g = groups()
    for n in TEST_GROUPS:
        if n in g:
            req("DELETE", f"/api/v1/groups/id/{g[n]['id']}/delete", tok=tok)
    for _ in range(len(TEST_URLS)):   # highest index first, so lower indexes never shift under us
        c = conf()
        present = [j for j, u in enumerate(c["OPENAI_API_BASE_URLS"]) if u in TEST_URLS]
        if not present:
            break
        i = max(present)
        assert i >= N_FAM, "refusing to remove a family position"
        urls = [u for j, u in enumerate(c["OPENAI_API_BASE_URLS"]) if j != i]
        keys = [k for j, k in enumerate(c["OPENAI_API_KEYS"]) if j != i]
        cfg = {}
        for k, v in (c.get("OPENAI_API_CONFIGS") or {}).items():
            if not k.isdigit() or int(k) < i:
                cfg[k] = v
            elif int(k) > i:
                cfg[str(int(k) - 1)] = v
        req("POST", "/openai/config/update", {"ENABLE_OPENAI_API": c.get("ENABLE_OPENAI_API"), "OPENAI_API_BASE_URLS": urls,
                                               "OPENAI_API_KEYS": keys, "OPENAI_API_CONFIGS": cfg}, tok)
    for f in FUNCS:
        cur = fn(f["fid"])
        if cur and cur.get("content") != f["rollback_content"]:
            req("POST", f"/api/v1/functions/id/{f['fid']}/update",
                {"id": f["fid"], "name": cur["name"], "content": f["rollback_content"], "meta": cur.get("meta") or {}}, tok)
    print("rollback steps sent")

# ---- readback + static isolation checks (every mode)
after, c, g = allmodels(), conf(), groups()
err = []
for m in fam_ids:
    if m in after and {k: h(after[m].get(k)) for k in KEYS} != fam_before[m]:
        err.append(f"{m} changed")
conn_after = fam_conn(c, N_FAM)
print("family connections unchanged (urls, keys, configs 0..%d):" % (N_FAM - 1), conn_after == conn_before)
if conn_after != conn_before:
    err.append("family connections changed")
db = sqlite3.connect("file:/app/backend/data/webui.db?mode=ro", uri=True)


def cfg(k):
    r = db.execute("select value from config where key=?", (k,)).fetchone()
    return None if r is None else (json.loads(r[0]) if isinstance(r[0], str) else r[0])


# C2: the EFFECTIVE task model, from the DB (env can be overridden by PersistentConfig)
tm = {k: cfg(k) for k in ("task.model.default", "task.model.external", "task.title.enable")}
print("C2 task model (DB):", {k: v for k, v in tm.items()}, "| hermes as task model:",
      any(str(tm.get(k) or "").startswith("hermes-agent-profiel") for k in ("task.model.default", "task.model.external")))
if any(str(tm.get(k) or "").startswith("hermes-agent-profiel") for k in ("task.model.default", "task.model.external")):
    err.append("C2 task model is a Hermes profile")
# C3 static: no public grants, no channels/direct connections, sharing off in every group and the default
stars = db.execute("select count(*) from access_grant where principal_id='*'").fetchone()[0]
counts = {t: db.execute(f'select count(*) from "{t}"').fetchone()[0] for t in ("channel", "shared_chat", "knowledge", "tool", "prompt", "skill")}
sharing_on = [n for n, gg in g.items() if any(v for v in ((gg.get("permissions") or {}).get("sharing") or {}).values())]
default_sharing = any(v for v in ((cfg("user.permissions") or {}).get("sharing") or {}).values())
print("C3 static: public grants", stars, "| channels.enable", cfg("channels.enable"), "| direct.enable", cfg("direct.enable"),
      "| rows", counts, "| groups with sharing on", len(sharing_on), "| default sharing on", default_sharing)
if stars or cfg("channels.enable") or cfg("direct.enable") or sharing_on or default_sharing or counts["shared_chat"]:
    err.append("C3 static")
if MODE in ("apply", "verify"):
    for p in PROFILES:
        urls = c["OPENAI_API_BASE_URLS"]
        keyok = p["conn_url"] in urls and urls.index(p["conn_url"]) >= N_FAM and c["OPENAI_API_KEYS"][urls.index(p["conn_url"])] == p["conn_key"]
        gg = g.get(p["group"])
        gid = (gg or {}).get("id")
        d = after.get(p["model_id"]) or {}
        gr = d.get("access_grants") or []
        mem = (req("POST", f"/api/v1/groups/id/{gid}/users", {}, tok) or []) if gid else []
        ids = [u.get("id") for u in mem] if isinstance(mem, list) else []
        tu = {u["id"] for u in test_users()}
        checks = {
            "connection+key": keyok,
            "group": bool(gid),
            "group perms == template+showcase": bool(gg) and h(gg.get("permissions")) == h(merge(g[p["template_group"]].get("permissions"), SHOW.get(p["group"]) or {})),
            "members only test accounts (C1)": all(i in tu for i in ids),
            "members <= 1": len(ids) <= 1,
            "model present+active": bool(d) and d.get("is_active") is not False,
            "one read grant = own group": len(gr) == 1 and gr[0].get("principal_id") == gid and gr[0].get("permission") == "read",
            "system prompt == neutralised": hashlib.sha256(((d.get("params") or {}).get("system") or "").encode()).hexdigest() == p["system_sha256"],
        }
        print(p["model_id"], checks, "| members:", len(ids))
        err += [f"{p['model_id']} {k}" for k, v in checks.items() if not v]
    # no family group may contain a test account, and no family model may be granted to a test group (C1)
    tu = {u["id"] for u in test_users()}
    for n, gg in g.items():
        if n in TEST_GROUPS:
            continue
        mem = req("POST", f"/api/v1/groups/id/{gg['id']}/users", {}, tok) or []
        if any(u.get("id") in tu for u in mem if isinstance(u, dict)):
            err.append(f"test account in {n}")
    tgids = {(g.get(n) or {}).get("id") for n in TEST_GROUPS}
    for m in fam_ids:
        if any(x.get("principal_id") in tgids for x in (after.get(m, {}).get("access_grants") or [])):
            err.append(f"{m} granted to a test group")
    for f in FUNCS:
        if hashlib.sha256(((fn(f["fid"]) or {}).get("content") or "").encode()).hexdigest() != f["sha256"]:
            err.append(f"function {f['fid']}")
if MODE == "rollback":
    if TEST_IDS & set(after) or TEST_GROUPS & set(g) or any(u in c["OPENAI_API_BASE_URLS"] for u in TEST_URLS) or test_users():
        err.append("rollback incomplete")
print("VERIFY", "0 fouten" if not err else err)
try:
    req("GET", "/api/v1/auths/signout", tok=tok)
except SystemExit:
    pass
sys.exit(1 if err else 0)
