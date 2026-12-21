"""Runs INSIDE the twin pod (kubectl exec -i ... python3 -c "$(cat twin-check.py)"; stdin carries user, password,
and optionally a third line with the T6 scenarios as JSON). Design section 4, tests T2 and T3-lite plus T4, T5, T6.
Logs in with the twin-owned admin, a 30 min access token, no LLAT stored. Prints one JSON line: counts, booleans and
entity or automation names only, never a secret. The verdict is made outside the pod by twin-eval.py.
T7 (kiosk screenshot for UI changes) is not implemented here: twin-eval.py reports it as SKIP."""
import asyncio, glob, json, os, re, sys, time, urllib.request, urllib.parse

B = "http://127.0.0.1:8123"
CID = B + "/"
ENT = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")


def post(path, body, headers=None, form=False):
    data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    h.update(headers or {})
    return json.load(urllib.request.urlopen(urllib.request.Request(B + path, data=data, headers=h), timeout=20))


def delete(path, H):
    try:
        urllib.request.urlopen(urllib.request.Request(B + path, headers=H, method="DELETE"), timeout=20).read()
    except Exception:
        pass


def get(path, H, timeout=60):
    return json.load(urllib.request.urlopen(urllib.request.Request(B + path, headers=H), timeout=timeout))


# ---- T4: static sweeps (pure functions, unit tested in test_twin_check.py)
def nested_bare_conditions(actions, where, nested=False):
    """A bare `condition:` action inside then/else/default/sequence/parallel only aborts that nested sequence and the
    run FALLS THROUGH to the next outer action (chg-2026-09-05-001, memory ha-condition-fallthrough). At the top
    level of an action list it does stop the run, so only nested ones are findings. Returns "where/path" strings."""
    out = []
    if isinstance(actions, dict):
        actions = [actions]
    if not isinstance(actions, list):
        return out
    for i, a in enumerate(actions):
        if not isinstance(a, dict):
            continue
        p = "%s/%d" % (where, i)
        if nested and "condition" in a:
            out.append(p)
        for k in ("then", "else", "default", "sequence"):
            if k in a:
                out += nested_bare_conditions(a[k], p + "/" + k, True)
        rep = a.get("repeat")
        if isinstance(rep, dict) and "sequence" in rep:
            out += nested_bare_conditions(rep["sequence"], p + "/repeat/sequence", True)
        ch = a.get("choose")
        if isinstance(ch, list):
            for j, opt in enumerate(ch):
                if isinstance(opt, dict) and "sequence" in opt:
                    out += nested_bare_conditions(opt["sequence"], "%s/choose/%d/sequence" % (p, j), True)
        par = a.get("parallel")
        if isinstance(par, list):
            for j, br in enumerate(par):
                out += nested_bare_conditions([br] if not (isinstance(br, dict) and "sequence" in br) else br["sequence"],
                                              "%s/parallel/%d" % (p, j), True)
    return out


def sweep_automations(autos, fname):
    """autos: list of automation dicts. Returns (nested findings, referenced entity ids as (automation, entity))."""
    nested, refs = [], []
    for n, a in enumerate(autos if isinstance(autos, list) else []):
        if not isinstance(a, dict):
            continue
        ident = str(a.get("id") or a.get("alias") or n)
        acts = a.get("actions", a.get("action"))
        nested += ["%s:%s:%s" % (fname, ident, p) for p in nested_bare_conditions(acts, "action")]
        for e in entity_refs(a):
            refs.append((ident, e))
    return sorted(set(nested)), refs


def entity_refs(node):
    """Literal entity ids under `entity_id:` keys (strings or lists); templates are ignored."""
    found = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "entity_id":
                vs = v if isinstance(v, list) else [v]
                found += [x for x in vs if isinstance(x, str) and ENT.match(x)]
            else:
                found += entity_refs(v)
    elif isinstance(node, list):
        for v in node:
            found += entity_refs(v)
    return found


def missing_refs(refs, registry, states, scenarios):
    """Referenced entities that exist nowhere on the twin. Entities that a T6 scenario provides as `given` mock states
    count as defined (the scenario is their definition)."""
    known = set(registry) | set(states) | {e for sc in scenarios for e in sc.get("given", {})}
    return sorted({"%s>%s" % (a, e) for a, e in refs if e not in known})


def load_yaml_lenient(path):
    import yaml

    class L(yaml.SafeLoader):
        pass

    L.add_multi_constructor("!", lambda loader, suffix, node: "<%s>" % suffix)
    with open(path) as f:
        return yaml.load(f, Loader=L)


def static_sweep(cfg="/config"):
    files = [cfg + "/automations.yaml"] + sorted(glob.glob(cfg + "/packages/**/*.yaml", recursive=True))
    nested, refs = [], []
    for f in files:
        if not os.path.exists(f):
            continue
        try:
            doc = load_yaml_lenient(f)
        except Exception:
            nested.append("%s:UNPARSEABLE" % os.path.relpath(f, cfg))
            continue
        autos = doc if os.path.basename(f) == "automations.yaml" else (doc or {}).get("automation") if isinstance(doc, dict) else None
        n, r = sweep_automations(autos, os.path.relpath(f, cfg))
        nested += n
        refs += r
    reg = set()
    try:
        reg = {e["entity_id"] for e in json.load(open(cfg + "/.storage/core.entity_registry"))["data"]["entities"]}
    except Exception:
        pass
    return sorted(set(nested)), refs, reg


# ---- T6: scenarios against traces
def check_expect(trace_paths, expect):
    bad = []
    for p in expect.get("reaches", []):
        if p not in trace_paths:
            bad.append("missing " + p)
    for p in expect.get("not_reaches", []):
        if p in trace_paths:
            bad.append("reached " + p)
    return bad


async def run_scenarios(scenarios, H, tok, states_by_id):
    import aiohttp
    results = []
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect("ws://127.0.0.1:8123/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": tok})
            if (await ws.receive_json()).get("type") != "auth_ok":
                return [{"id": "ws", "ok": False, "why": "ws auth failed"}]
            mid = 0
            for sc in scenarios:
                ent = sc["automation"]
                # a registry leftover of a removed automation is a state "unavailable" with restored=true: not present
                if ent not in states_by_id or states_by_id[ent]["state"] == "unavailable":
                    results.append({"id": sc["id"], "ok": True, "skipped": True, "why": "automation not present"})
                    continue
                for e, v in sc.get("given", {}).items():
                    post("/api/states/" + e, {"state": str(v)}, H)
                item = states_by_id[ent]["attributes"].get("id")
                before = set()
                mid += 1
                await ws.send_json({"id": mid, "type": "trace/list", "domain": "automation", "item_id": item})
                r = await ws.receive_json()
                before = {t["run_id"] for t in (r.get("result") or [])}
                post("/api/services/automation/trigger", {"entity_id": ent, "skip_condition": True}, H)
                await asyncio.sleep(3)
                mid += 1
                await ws.send_json({"id": mid, "type": "trace/list", "domain": "automation", "item_id": item})
                r = await ws.receive_json()
                new = [t for t in (r.get("result") or []) if t["run_id"] not in before]
                if not new:
                    results.append({"id": sc["id"], "ok": False, "why": "no trace recorded"})
                    for e in sc.get("given", {}):
                        delete("/api/states/" + e, H)
                    continue
                mid += 1
                await ws.send_json({"id": mid, "type": "trace/get", "domain": "automation", "item_id": item,
                                    "run_id": new[-1]["run_id"]})
                t = (await ws.receive_json()).get("result") or {}
                bad = check_expect(set((t.get("trace") or {}).keys()), sc.get("expect", {}))
                results.append({"id": sc["id"], "ok": not bad, "why": "; ".join(bad)})
                for e in sc.get("given", {}):          # mock states leave no residue (entity counts stay at the baseline)
                    delete("/api/states/" + e, H)
    return results


def main():
    USER = sys.stdin.readline().rstrip("\n")
    PW = sys.stdin.readline().rstrip("\n")
    sc_line = sys.stdin.readline().strip()
    scenarios = json.loads(sc_line) if sc_line else []
    flow = post("/auth/login_flow", {"client_id": CID, "handler": ["homeassistant", None], "redirect_uri": CID})
    res = post("/auth/login_flow/" + flow["flow_id"], {"username": USER, "password": PW, "client_id": CID})
    tok = post("/auth/token", {"grant_type": "authorization_code", "code": res["result"], "client_id": CID}, form=True)["access_token"]
    H = {"Authorization": "Bearer " + tok}
    cfg = get("/api/config", H, 20)
    st = get("/api/states", H)
    un = sum(1 for s in st if s["state"] in ("unavailable", "unknown"))
    by_id = {s["entity_id"]: s for s in st}
    out = {"state": cfg["state"], "location_name": cfg["location_name"], "version": cfg["version"],
           "entities": len(st), "unavailable_or_unknown": un}
    # T4
    nested, refs, reg = static_sweep()
    out["t4_automations_unavailable"] = sorted(s["entity_id"] for s in st
                                              if s["entity_id"].startswith("automation.") and s["state"] == "unavailable")
    out["t4_nested_bare_condition"] = nested
    out["t4_missing_refs"] = missing_refs(refs, reg, set(by_id), scenarios) if reg else None
    # T5
    tpl = set()
    try:
        tpl = {e["entity_id"] for e in json.load(open("/config/.storage/core.entity_registry"))["data"]["entities"]
               if e.get("platform") == "template"}
    except Exception:
        pass
    out["t5_template_unavailable"] = sorted(e for e in tpl if e in by_id and by_id[e]["state"] in ("unavailable", "unknown"))
    try:
        out["t5_template_errors"] = sum(1 for l in open("/config/home-assistant.log", errors="replace") if "TemplateError" in l)
    except Exception:
        out["t5_template_errors"] = None
    # T6
    out["t6"] = asyncio.run(run_scenarios(scenarios, H, tok, by_id)) if scenarios else []
    print(json.dumps(out))
    sys.exit(0 if cfg["state"] == "RUNNING" and cfg["location_name"] == "TWIN" else 1)


if __name__ == "__main__":
    main()
