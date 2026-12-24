#!/usr/bin/env python3
# pka:summary=Installs the progress filter as gezin_voortgang_test on the two team test models only, with rollback
"""Try a new owui/voortgang.py on the test models without touching gezin_voortgang (which the family models use).

  OWUI_ADMIN_KEY=... bin/owui-voortgang-test install  --url URL --state FILE
  OWUI_ADMIN_KEY=... bin/owui-voortgang-test rollback --url URL --state FILE

install: creates function gezin_voortgang_test (never global), attaches it to hermes-agent-profiel-test and
hermes-agent-profiel-test-kind only and takes gezin_voortgang off those two. Every other model and function
gezin_voortgang are read back and must be equal; if not, the own changes are undone and the exit code is 1.
The state file (mode 600, must not exist yet) is what rollback restores. Writes outside the two test models and the
test function are refused in Api.write, so a family model cannot be written. The key is never printed.
"""
import argparse, hashlib, json, os, sys, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FID, OUD = "gezin_voortgang_test", "gezin_voortgang"
# model id -> test profile folder
TEST = {"hermes-agent-profiel-test": "test-volwassen", "hermes-agent-profiel-test-kind": "test-kind"}
FPAD = f"/api/v1/functions/id/{FID}"
VELDEN = ("id", "name", "base_model_id", "params", "meta", "access_grants", "is_active")


class Fout(Exception):
    pass


class Api:
    def __init__(self, url, key):
        self.url, self.key = url.rstrip("/"), key

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode() or "null")
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise Fout(f"API-fout {getattr(e, 'code', '')} op {method} {path}")


def write(api, method, path, body=None):
    """The only door for changes: the test function, and the two test models."""
    functie = (method, path) in (("POST", FPAD + "/update"), ("POST", FPAD + "/toggle"), ("DELETE", FPAD + "/delete"))
    nieuw = (method, path) == ("POST", "/api/v1/functions/create") and (body or {}).get("id") == FID
    model = (method, path) == ("POST", "/api/v1/models/model/update") and (body or {}).get("id") in TEST
    if not (functie or nieuw or model):
        raise Fout(f"geweigerd: {method} {path}")
    return api.call(method, path, body)


def bron():
    """owui/voortgang.py with TEKST for the two test models only, chosen as bin/render-bundle does."""
    teksten = json.loads((ROOT / "content" / "teksten.json").read_text(encoding="utf-8"))["voortgang"]
    tekst = {}
    for mid, map_ in TEST.items():
        p = json.loads((ROOT / "content" / "test-profielen" / map_ / "profile.json").read_text(encoding="utf-8"))
        if "hermes-agent-" + p["id"] != mid:
            raise Fout(f"testprofiel {map_} hoort niet bij {mid}")
        tekst[mid] = teksten["kind" if p["rol"] == "kind" else "web" if p.get("web") else "standaard"]
    return (ROOT / "owui" / "voortgang.py").read_text(encoding="utf-8").replace(
        "{{TEKST}}", json.dumps(dict(sorted(tekst.items())), ensure_ascii=False))


def modellen(api):
    """Every configured model, comparable: timestamps and grant row ids left out."""
    uit = {}
    for m in (api.call("GET", "/api/v1/models/export") or []) + (api.call("GET", "/api/v1/models/base") or []):
        r = {k: m.get(k) for k in VELDEN}
        r["access_grants"] = sorted(
            ({k: g.get(k) for k in ("principal_type", "principal_id", "permission")} for g in m.get("access_grants") or []),
            key=lambda g: json.dumps(g, sort_keys=True))
        uit[m["id"]] = r
    return uit


def functie(api, fid):
    """None when absent. Open WebUI answers 401 for an unknown id, so look in the list first."""
    if not any(x.get("id") == fid for x in (api.call("GET", "/api/v1/functions/") or [])):
        return None
    f = api.call("GET", f"/api/v1/functions/id/{fid}") or {}
    return {k: f.get(k) for k in ("name", "content", "meta", "is_active", "is_global")}


def ids(model):
    return list((model.get("meta") or {}).get("filterIds") or [])


def zet_filters(api, mid, wanted):
    """Give one test model the OUD/FID membership of the list wanted (its order too when the other filters are unchanged);
    every other field and filter stays."""
    m = modellen(api)[mid]
    nu = ids(m)
    anders = [i for i in nu if i not in (OUD, FID)]
    nieuw = list(wanted) if anders == [i for i in wanted if i not in (OUD, FID)] else \
        anders + [i for i in wanted if i in (OUD, FID)]
    if nieuw != nu:
        write(api, "POST", "/api/v1/models/model/update", dict(m, meta=dict(m.get("meta") or {}, filterIds=nieuw)))


def zonder_filters(m):
    """A test model without the two ids this script may change."""
    meta = dict(m.get("meta") or {})
    meta["filterIds"] = [i for i in meta.get("filterIds") or [] if i not in (OUD, FID)]
    return dict(m, meta=meta)


def controle(api, voor, oud_voor):
    na = modellen(api)
    fout = [f"model {m} is veranderd" for m in sorted(set(voor) | set(na))
            if m not in TEST and voor.get(m) != na.get(m)]
    fout += [f"testmodel {m}: meer veranderd dan de filters" for m in TEST
             if m not in na or zonder_filters(na[m]) != zonder_filters(voor[m])]
    if functie(api, OUD) != oud_voor:
        fout.append(f"functie {OUD} is veranderd")
    return fout


def herstel(api, staat):
    """Back to the saved state: filters of the two test models, then the test function."""
    for mid, wanted in staat["filters"].items():
        zet_filters(api, mid, wanted)
    nu, was = functie(api, FID), staat["functie"]
    if nu is None:
        if was is not None:
            write(api, "POST", "/api/v1/functions/create",
                  {"id": FID, "name": was["name"], "content": was["content"], "meta": was["meta"]})
            nu = functie(api, FID)
        else:
            return
    if was is None:
        write(api, "DELETE", FPAD + "/delete")
        return
    if any(nu[k] != was[k] for k in ("name", "content", "meta")):
        write(api, "POST", FPAD + "/update", {"id": FID, "name": was["name"], "content": was["content"], "meta": was["meta"]})
    if functie(api, FID)["is_active"] != was["is_active"]:
        write(api, "POST", FPAD + "/toggle")


def install(api, pad):
    code = bron()
    voor = modellen(api)
    for mid in TEST:
        if mid not in voor:
            raise Fout(f"testmodel {mid} heeft geen configuratie; niets gewijzigd")
    for mid, m in voor.items():
        if mid not in TEST and FID in ids(m):
            raise Fout(f"{FID} hangt al aan {mid}; niets gewijzigd")
    oud, was = functie(api, OUD), functie(api, FID)
    if oud and oud["is_global"]:
        raise Fout(f"{OUD} is globaal, loskoppelen per model werkt dan niet; niets gewijzigd")
    if was and was["is_global"]:
        raise Fout(f"{FID} is globaal; niets gewijzigd")
    staat = {"functie": was, "filters": {m: ids(voor[m]) for m in TEST}}
    try:
        fd = os.open(pad, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Fout("statusbestand bestaat al; eerst rollback")
    with os.fdopen(fd, "w", encoding="utf-8") as h:
        json.dump(staat, h)
    try:
        body = {"id": FID, "name": "Gezin voortgang test", "content": code,
                "meta": {"description": "Alleen de twee testmodellen"}}
        write(api, "POST", FPAD + "/update" if was else "/api/v1/functions/create", body)
        nieuw = functie(api, FID)
        if not nieuw or nieuw["is_global"] or hashlib.sha256(nieuw["content"].encode()).digest() != \
                hashlib.sha256(code.encode()).digest():
            raise Fout(f"{FID}: ontbreekt, globaal of andere inhoud")
        for mid in TEST:
            zet_filters(api, mid, [i for i in ids(voor[mid]) if i not in (OUD, FID)] + [FID])
        if not nieuw["is_active"]:
            write(api, "POST", FPAD + "/toggle")
        fout = controle(api, voor, oud)
        na, f = modellen(api), functie(api, FID)
        fout += [f"testmodel {m}: filters niet gezet" for m in TEST if FID not in ids(na[m]) or OUD in ids(na[m])]
        if not f["is_active"] or f["is_global"]:
            fout.append(f"{FID} niet actief of globaal")
        if fout:
            raise Fout("; ".join(fout))
    except BaseException as e:
        try:
            herstel(api, staat)
            rest = controle(api, voor, oud)
            if rest or functie(api, FID) != was or any(modellen(api)[m] != voor[m] for m in TEST):
                raise Fout("; ".join(rest) or "teststand wijkt af")
        except Exception as h:
            raise Fout(f"AFGEBROKEN ({e}); terugdraaien NIET volledig ({h}); statusbestand blijft staan")
        os.unlink(pad)
        raise Fout(f"AFGEBROKEN en teruggedraaid: {e}")


def rollback(api, pad):
    try:
        staat = json.loads(Path(pad).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Fout("statusbestand ontbreekt of is kapot; niets gewijzigd")
    voor, oud = modellen(api), functie(api, OUD)
    if set(staat["filters"]) != set(TEST) or any(m not in voor for m in TEST):
        raise Fout("statusbestand of testmodellen kloppen niet; niets gewijzigd")
    if any(FID in ids(m) for i, m in voor.items() if i not in TEST):
        raise Fout(f"{FID} hangt aan een ander model; niets gewijzigd")
    herstel(api, staat)
    fout = controle(api, voor, oud)
    na = modellen(api)
    fout += [f"testmodel {m}: filters niet hersteld" for m, w in staat["filters"].items()
             if any((i in ids(na[m])) != (i in w) for i in (OUD, FID))]
    if fout:
        raise Fout("; ".join(fout))
    os.unlink(pad)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("actie", choices=("install", "rollback"))
    ap.add_argument("--url", required=True)
    ap.add_argument("--state", required=True)
    a = ap.parse_args(argv)
    key = os.environ.get("OWUI_ADMIN_KEY", "")
    if not key:
        print("OWUI_ADMIN_KEY ontbreekt")
        return 1
    try:
        (install if a.actie == "install" else rollback)(Api(a.url, key), a.state)
    except Fout as e:
        print("FOUT:", e)
        return 1
    print(f"owui-voortgang-test: {a.actie} klaar, andere modellen gelijk")
    return 0


if __name__ == "__main__":
    sys.exit(main())
