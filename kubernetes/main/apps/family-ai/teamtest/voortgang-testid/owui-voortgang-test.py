#!/usr/bin/env python3
# pka:summary=Installs the progress filter as gezin_voortgang_test2 on the two team test models only, with rollback
"""Try a new owui/voortgang.py on the test models without touching gezin_voortgang (which the family models use).

  OWUI_ADMIN_KEY=... bin/owui-voortgang-test install  --url URL
  OWUI_ADMIN_KEY=... bin/owui-voortgang-test rollback --url URL

Install creates gezin_voortgang_test2 or reuses a non-global copy with byte-identical rendered code.
It activates the function if needed and replaces gezin_voortgang_test on the two test models only.
Model grants are compared on readback and omitted from writes. On failure, install restores the filters
and deactivates test2 if this run created or activated it. Rollback restores both filters and verifies
test2 is inactive if present. A global test2 still gets deactivated and rollback exits 1.
Neither action replaces function code or deletes a function. The key is never printed.
"""
import argparse, json, os, sys, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FID, OUD, BASIS = "gezin_voortgang_test2", "gezin_voortgang_test", "gezin_voortgang"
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
    functie = (method, path) == ("POST", FPAD + "/toggle") and body is None
    nieuw = (method, path) == ("POST", "/api/v1/functions/create") and (body or {}).get("id") == FID
    model = (method, path) == ("POST", "/api/v1/models/model/update") and (body or {}).get("id") in TEST
    if not (functie or (nieuw and body.get("is_global", False) is False) or model):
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


def testfilter(m):
    filters = (m.get("meta") or {}).get("filterIds")
    if not isinstance(filters, list) or BASIS in filters or filters.count(OUD) + filters.count(FID) != 1:
        raise Fout(f'onverwachte filters op {m["id"]}')
    return OUD if OUD in filters else FID


def zet_filters(api, mid, doel, pogingen=None):
    """Replace the test filter in place on a fresh copy of the model."""
    m = modellen(api)[mid]
    nu = testfilter(m)
    if nu != doel:
        nieuw = ids(m)
        nieuw[nieuw.index(nu)] = doel
        m = dict(m, meta=dict(m["meta"], filterIds=nieuw))
        if pogingen is not None:
            pogingen.append(mid)  # A timeout or SIGTERM may hide a successful write.
        # Open WebUI 0.11.4 preserves concurrent grant changes only when the key is omitted.
        write(api, "POST", "/api/v1/models/model/update", {k: v for k, v in m.items() if k != "access_grants"})
    elif doel == FID:
        raise Fout(f"{mid} is intussen gewijzigd")
    return m


def zonder_filters(m):
    """A test model without the two ids this script may change."""
    meta = dict(m.get("meta") or {})
    meta["filterIds"] = [i for i in meta.get("filterIds") or [] if i not in (OUD, FID)]
    return dict(m, meta=meta)


def controle(api, voor, functies):
    na = modellen(api)
    fout = [f"model {m} is veranderd" for m in sorted(set(voor) | set(na))
            if m not in TEST and voor.get(m) != na.get(m)]
    fout += [f"testmodel {m}: meer veranderd dan de filters" for m in TEST
             if m not in na or zonder_filters(na[m]) != zonder_filters(voor[m])]
    fout += [f"testmodel {m}: filters niet gezet" for m in TEST if m in na and ids(na[m]) != ids(voor[m])]
    for fid, was in functies.items():
        if functie(api, fid) != was:
            fout.append(f"functie {fid} is veranderd")
    if fout:
        raise Fout("; ".join(fout))


def zet_uit(api):
    nieuw = functie(api, FID)
    if nieuw is None:
        return
    globaal = nieuw["is_global"]
    if nieuw["is_active"] is True:
        write(api, "POST", FPAD + "/toggle")
        nieuw = functie(api, FID)
    if not nieuw or nieuw["is_active"] is not False:
        raise Fout(f"{FID} niet aantoonbaar inactief")
    if globaal is True or nieuw["is_global"] is True:
        raise Fout(f"{FID} is globaal ingesteld en nu inactief")
    if globaal is not False or nieuw["is_global"] is not False:
        raise Fout(f"{FID} mogelijk globaal")


def herstel(api, voor, pogingen, uitschakelen):
    """Undo attempted model writes and any activation owned by this install."""
    for mid in pogingen:
        try:
            zet_filters(api, mid, OUD)
        except BaseException:
            pass  # A failed request may have landed. Check both models below.
    if uitschakelen:
        zet_uit(api)
    na = modellen(api)
    if any(na.get(m) != voor[m] for m in TEST) or any(FID in ids(m) for m in na.values()):
        raise Fout("teststand wijkt af")


def vooraf(api, installatie):
    voor = modellen(api)
    for mid in TEST:
        if mid not in voor:
            raise Fout(f"testmodel {mid} heeft geen configuratie; niets gewijzigd")
        if testfilter(voor[mid]) == FID and installatie:
            raise Fout(f"{FID} hangt al aan {mid}")
    for mid, m in voor.items():
        if mid in TEST:
            continue
        if not isinstance((m.get("meta") or {}).get("filterIds", []), list):
            raise Fout(f"ongeldige filters op {mid}")
        if {OUD, FID}.intersection(ids(m)):
            raise Fout(f"testfilter hangt aan {mid}")
    oud, basis = functie(api, OUD), functie(api, BASIS)
    if not oud or oud["is_global"] is not False:
        raise Fout(f"{OUD} ontbreekt of is globaal")
    if installatie and basis and basis["is_global"] is not False:
        raise Fout(f"{BASIS} is globaal")
    return voor, {OUD: oud, BASIS: basis}


def install(api):
    code = bron()
    voor, functies = vooraf(api, True)
    nieuw = functie(api, FID)
    uitschakelen = False
    verwacht, pogingen = voor.copy(), []
    try:
        if nieuw is None:
            body = {"id": FID, "name": "Gezin voortgang test 2", "content": code,
                    "meta": {"description": "Alleen de twee testmodellen"}}
            write(api, "POST", "/api/v1/functions/create", body)
            uitschakelen = True  # A create conflict leaves the other writer's function alone.
            nieuw = functie(api, FID)
        if not nieuw or nieuw["is_global"] is not False or nieuw["content"] != code:
            raise Fout(f"{FID}: ontbreekt, globaal of andere inhoud")
        if nieuw["is_active"] is False:
            uitschakelen = True  # The toggle may land even if its response is lost.
            write(api, "POST", FPAD + "/toggle")
        nieuw = functie(api, FID)
        if not nieuw or nieuw["is_active"] is not True or nieuw["is_global"] is not False or nieuw["content"] != code:
            raise Fout(f"{FID} niet actief, globaal of gewijzigd")
        for mid in TEST:
            verwacht[mid] = zet_filters(api, mid, FID, pogingen)
        controle(api, verwacht, {**functies, FID: nieuw})
    except BaseException as e:
        try:
            herstel(api, voor, pogingen, uitschakelen)
        except BaseException as h:
            raise Fout(f"AFGEBROKEN ({e}); terugdraaien NIET volledig ({h})")
        raise Fout(f"AFGEBROKEN ({e}); modelwijzigingen volledig teruggedraaid, functie niet verwijderd")


def rollback(api):
    verwacht, functies = vooraf(api, False)
    for mid in TEST:
        verwacht[mid] = zet_filters(api, mid, OUD)
    zet_uit(api)
    controle(api, verwacht, functies)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("actie", choices=("install", "rollback"))
    ap.add_argument("--url", required=True)
    a = ap.parse_args(argv)
    key = os.environ.get("OWUI_ADMIN_KEY", "")
    if not key:
        print("OWUI_ADMIN_KEY ontbreekt")
        return 1
    try:
        (install if a.actie == "install" else rollback)(Api(a.url, key))
    except Fout as e:
        print("FOUT:", e)
        return 1
    print(f"owui-voortgang-test: {a.actie} klaar, andere modellen gelijk")
    return 0


if __name__ == "__main__":
    sys.exit(main())
