#!/usr/bin/env python3
# pka:summary=Sets the Dutch start suggestions and the honest "what I can and cannot do" block on the family agent models (Open WebUI 0.11.4)
"""Startscherm als showcase (tsk-2026-11-28-203). Vendor mechanism first (AGR-026): Open WebUI's own per-model
`meta.suggestion_prompts` (the tiles on an empty chat) and `params.system` (the block the agent answers from when asked
what it can do). Own build only for the generation from one catalogue; the checked alternative, the global admin setting
`default_prompt_suggestions`, is for every model alike and cannot differ per profile kind.

  OWUI_ADMIN_KEY=... bin/owui-startscherm --url URL [--kan a,b,c] [--model ID=Naam:rol ...] [--dry-run | --verify-only | --terugdraaien]

- content/kunnen.json is the one list of what can and cannot be done (key, sentence when on, sentence when off);
  content/startsuggesties.json holds the examples per kind (volwassen, kind), each with the keys it needs (`vereist`).
- --kan: the keys that are on for this run (default: "nu_aan" in kunnen.json, what is measured today). An example whose keys are
  not all on is NOT shown. The block says what works and, as "nog niet", what does not: never a tile for something that fails.
- --model: REQUIRED (Argus S1, 29 Nov): ids to touch with name and kind (volwassene or kind). No default; without it the script refuses.
  A test profile is added as `--model hermes-agent-profiel-test=Test:volwassene`.
- Written: `meta.suggestion_prompts` ([{content, title:[titel, ondertitel]}]) and the block WAT JE KUNT (between its own
  start and end line) in `params.system`, put BEFORE a DOCUMENTEN block when there is one (bin/owui-document cuts from its
  own line to the end). Name, base model, other meta and params, grants and the active flag stay as they are.
- read-back: per model the tiles and the block are exactly as generated; a model outside the run carries neither unless it is
  a profile agent outside this run's selection. Any difference exits 1. --terugdraaien removes both again.
The key is read from the environment and never printed. Nothing of any chat is read.
"""
import argparse
import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Small own copy of the few helpers that bin/owui-document (not on this line) offered, so this tool stands alone.
import types
import urllib.error
import urllib.request


def _profielen() -> dict:
    uit = {}
    for d in sorted((ROOT / "content" / "profiles").iterdir()):
        if (d / "profile.json").is_file():
            p = json.loads((d / "profile.json").read_text(encoding="utf-8"))
            uit["hermes-agent-" + p["id"]] = (p["naam"], p["rol"])
    return uit


class _Api:
    def __init__(self, url, key, dry):
        self.url, self.key, self.dry = url.rstrip("/"), key, dry

    def call(self, method, path, body=None, schrijf=False):
        if schrijf and self.dry:
            print(f"DRY {method} {path}")
            return None
        req = urllib.request.Request(self.url + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            if e.code in (401, 404) and method == "GET":
                return None
            raise SystemExit(f"API-fout {e.code} op {method} {path}: {e.read().decode(errors='replace')[:300]}")


def _model_form(m: dict, meta: dict, params: dict) -> dict:
    form = {"id": m["id"], "name": m.get("name") or m["id"], "base_model_id": m.get("base_model_id"), "meta": meta,
            "params": params, "is_active": m.get("is_active", True)}
    if "access_grants" in m:   # Argus condition 1: the update resets omitted fields, so send the existing grants back unchanged
        form["access_grants"] = m["access_grants"]
    return form


def _grants(m: dict) -> list:
    return sorted((g.get("principal_type"), g.get("principal_id"), g.get("permission")) for g in (m or {}).get("access_grants") or [])


def _zonder_blok(system: str) -> str:
    """The system text without a DOCUMENTEN block (that block runs to the end of the text)."""
    i = (system or "").find("DOCUMENTEN\n")
    return (system or "")[:i].rstrip("\n") if i >= 0 else (system or "")


def _met_blok(system: str, blok: str) -> str:
    kaal = _zonder_blok(system)
    return kaal + ("\n\n" if kaal else "") + blok.rstrip("\n")


od = types.SimpleNamespace(KOP="DOCUMENTEN\n", profielen=_profielen, Api=_Api, model_form=_model_form,
                           zonder_blok=_zonder_blok, met_blok=_met_blok, grants=_grants)

BEGIN, EIND = "WAT JE KUNT\n", "EINDE WAT JE KUNT"
SOORT = {"volwassene": "volwassen", "kind": "kind"}


def catalogus():
    return json.loads((ROOT / "content" / "kunnen.json").read_text(encoding="utf-8"))


def groene_taken(pad, soort: str) -> set:
    """Screen-test task ids that are green for this kind in a resultaten.json: at least one measurement, and every one is "werkt"."""
    per = {}
    persona = {t["id"]: t["persona"] for t in json.loads((ROOT / "eval" / "schermtest-taken.json").read_text(encoding="utf-8"))["taken"]}
    for r in json.loads(Path(pad).read_text(encoding="utf-8")):
        # the fixed start-screen cases are also called S1 and S2: they are not the persona tasks S2 and so on
        if r.get("geval") in ("S1", "S2") and not str(r.get("stap", "")).startswith(persona.get(r.get("geval"), "\0")):
            continue
        if r.get("profiel") == soort:
            per.setdefault(str(r.get("geval")), []).append(r.get("uitkomst") == "werkt")
    return {g for g, ok in per.items() if ok and all(ok)}


def tegels(soort: str, kan: set, groen=None) -> list:
    """The tiles for this kind: only examples whose every key is on and, with a screen-test result (groen), whose task is green.
    Titles are the tile's two lines."""
    uit = []
    for v in json.loads((ROOT / "content" / "startsuggesties.json").read_text(encoding="utf-8"))[soort]:
        if groen is not None and v.get("taak") not in groen.get(soort, set()):
            continue
        if set(v["vereist"]) <= kan:
            uit.append({"content": v["tekst"], "title": [v["titel"], v["ondertitel"]]})
    return uit


def blok(naam: str, soort: str, kan: set) -> str:
    c = catalogus()
    wel = [m["kan"] for m in c["mogelijkheden"] if soort in m["soorten"] and m["sleutel"] in kan]
    niet = [m["nog_niet"] for m in c["mogelijkheden"] if soort in m["soorten"] and m["sleutel"] not in kan]
    niet += c["altijd_niet"][soort]
    t = [BEGIN.rstrip("\n"),
         f"Vraagt {naam} wat je kunt of wat je allemaal kunt doen, of ziet het er naar uit dat {naam} niet weet wat er kan,",
         "antwoord dan kort en eerlijk in gewoon Nederlands met deze twee lijstjes, met een voorbeeld bij een paar dingen die",
         "wel kunnen. Beloof niets wat hier niet staat en zeg nooit dat iets kan terwijl het bij 'nog niet' staat; bied dan",
         ("alleen aan om een ouder te vragen." if soort == "kind" else "wel de beste omweg aan die er is."),
         "Dit kan je wel:"] + [f"- {x}" for x in wel] + ["Dit kan je nog niet:"] + [f"- {x}" for x in niet]
    if kan & {"word", "pdf", "excel", "pptx"}:   # 22-12 (tsk-2026-12-22-105): the model wrote made-up file paths and "download_file|..."
        t.append(f"Een Word-, PDF-, Excel- of PowerPoint-bestand maak je niet zelf: zet de tekst, tabel of dia's volledig in je antwoord "
                 f"en zeg dat {naam} het met de knop onder het antwoord downloadt. Schrijf nooit een bestandspad, bestandslink of download_file.")
    return "\n".join(t + [EIND])


def met_blok(system: str, nieuw: str) -> str:
    """The system text with our block set: replaced in place, else put before a DOCUMENTEN block, else appended."""
    rest = zonder_blok(system)
    i = rest.find(od.KOP)
    if i >= 0:
        return (rest[:i].rstrip("\n") + ("\n\n" if rest[:i].strip() else "") + nieuw + "\n\n" + rest[i:]).strip("\n")
    return (rest + ("\n\n" if rest else "") + nieuw).strip("\n")


def zonder_blok(system: str) -> str:
    s = system or ""
    i = s.find(BEGIN)
    if i < 0:
        return s
    j = s.find(EIND, i)
    j = len(s) if j < 0 else j + len(EIND)
    return (s[:i].rstrip("\n") + ("\n\n" if s[:i].strip() and s[j:].strip() else "") + s[j:].lstrip("\n")).strip("\n")


def modellen_van(args) -> dict:
    if not args:   # Argus S1: no default, a run never touches the family profiles by accident
        sys.exit("--model ID=Naam:volwassene|kind is verplicht; zonder --model doet dit script niets (geen standaardprofielen)")
    if args:
        uit = {}
        for a in args:
            mid, _, rest = a.partition("=")
            naam, _, rol = rest.partition(":")
            if not mid or not naam or rol not in SOORT:
                sys.exit(f"--model verwacht ID=Naam:volwassene|kind, kreeg {a!r}")
            uit[mid] = (naam, rol)
        return uit
    return {}


def eigen_tegels(tegels_) -> bool:
    """True when every tile in the list is one of ours (its text is in content/startsuggesties.json): then it is ours to replace or remove."""
    van_ons = {v["tekst"] for soort in ("volwassen", "kind") for v in json.loads((ROOT / "content" / "startsuggesties.json").read_text(encoding="utf-8"))[soort]}
    return all(isinstance(t, dict) and t.get("content") in van_ons for t in tegels_ or [])


def toepassen(api, modellen, kan, terug, overschrijf=False, groen=None):
    geladen = {}
    for mid in modellen:     # first look at every model, then write: a refusal changes nothing at all
        m = api.call("GET", f"/api/v1/models/model?id={mid}")
        if not m:
            raise SystemExit(f"FOUT: model {mid} bestaat niet in Open WebUI (eerst bin/owui-apply)")
        bestaand = (m.get("meta") or {}).get("suggestion_prompts")
        if bestaand and not eigen_tegels(bestaand) and not overschrijf:
            # Codex 28 Nov: never wipe start tiles somebody else set (and that --terugdraaien could not bring back)
            raise SystemExit(f"FOUT: model {mid} heeft startsuggesties die niet van dit script zijn; niets gewijzigd. Met --overschrijf gaan ze verloren.")
        geladen[mid] = m
    for mid, (naam, rol) in modellen.items():
        m = geladen[mid]
        meta, params = dict(m.get("meta") or {}), dict(m.get("params") or {})
        if terug:
            meta.pop("suggestion_prompts", None)
            rest = zonder_blok(params.get("system", ""))
            params["system"] = rest
            if not rest:
                params.pop("system", None)
        else:
            soort = SOORT[rol]
            meta["suggestion_prompts"] = tegels(soort, kan, groen)
            params["system"] = met_blok(params.get("system", ""), blok(naam, soort, kan))
        api.call("POST", "/api/v1/models/model/update", od.model_form(m, meta, params), schrijf=True)
    return geladen


def grants_terugcontrole(api, geladen) -> int:
    """Argus condition 1: read every written model back; when its grants differ from before, restore the old model
    (update, then the access endpoint) and fail. Returns the number of models restored."""
    kapot = []
    for mid, voor in geladen.items():
        na = api.call("GET", f"/api/v1/models/model?id={mid}")
        if od.grants(na) != od.grants(voor):
            kapot.append(mid)
    # Keep the grants from before in the output first: they are ids and rights, no secrets, and enough to restore by hand.
    for mid in kapot:
        print(f"GRANTS VOOR {mid}: {json.dumps(geladen[mid].get('access_grants') or [])}")
    for mid in kapot:
        voor = geladen[mid]
        try:   # one failing restore must not leave the other models unrestored (Argus 21 Dec)
            api.call("POST", "/api/v1/models/model/update",
                     od.model_form(voor, voor.get("meta") or {}, voor.get("params") or {}), schrijf=True)
            api.call("POST", "/api/v1/models/model/access/update",
                     {"id": mid, "access_grants": voor.get("access_grants") or []}, schrijf=True)
            hersteld = od.grants(api.call("GET", f"/api/v1/models/model?id={mid}")) == od.grants(voor)
        except (SystemExit, OSError) as e:
            print(f"FOUT: model {mid}: herstel mislukt ({e})")
            hersteld = False
        if hersteld:
            print(f"FOUT: model {mid}: toegang (grants) wijkt na de update af van voor; teruggezet en teruggelezen")
        else:
            print(f"FOUT: model {mid}: NIET HERSTELD; zet de toegang met de hand terug (regel GRANTS VOOR)")
    return len(kapot)


def verifieer(api, modellen, kan, terug, alle_profielen, groen=None) -> int:
    fout = []
    alle = {m["id"]: m for m in (api.call("GET", "/api/v1/models/export") or []) + (api.call("GET", "/api/v1/models/base") or [])}
    for mid, m in alle.items():
        meta, system = (m.get("meta") or {}), ((m.get("params") or {}).get("system") or "")
        heeft = bool(meta.get("suggestion_prompts")) or BEGIN in system
        if mid in modellen and not terug:
            naam, rol = modellen[mid]
            soort = SOORT[rol]
            if (meta.get("suggestion_prompts") or []) != tegels(soort, kan, groen):
                fout.append(f"model {mid}: startsuggesties wijken af van wat hoort")
            if blok(naam, soort, kan) not in system:
                fout.append(f"model {mid}: blok WAT JE KUNT ontbreekt of wijkt af")
            i, j = system.find(BEGIN), system.find(od.KOP)
            if i >= 0 and j >= 0 and j < i:
                fout.append(f"model {mid}: blok staat na DOCUMENTEN (zou door owui-document worden afgesneden)")
        elif alle_profielen and mid in alle_profielen and mid not in modellen:
            continue
        elif heeft:
            fout.append(f"model {mid}: heeft startsuggesties of blok terwijl dat niet hoort")
    for mid in modellen:
        if mid not in alle:
            fout.append(f"model {mid} ontbreekt")
    for x in fout:
        print("FOUT:", x)
    print(f"owui-startscherm: {len(alle)} modellen gecontroleerd, {len(fout)} fouten")
    return 1 if fout else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--kan", default="", help="comma list of keys that are on, REQUIRED when writing (Argus condition 3); only dry-run, verify-only and --terugdraaien fall back to nu_aan")
    ap.add_argument("--model", action="append", default=[], help="ID=Naam:volwassene|kind (repeatable), REQUIRED: there is no default (Argus S1)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--terugdraaien", action="store_true")
    ap.add_argument("--overschrijf", action="store_true", help="also replace (or remove) start tiles that are not ours; they are lost")
    ap.add_argument("--groen", metavar="RESULTATEN.json", help="resultaten.json of the screen test (eval/schermtest.py): a tile only goes on when its task is green for that kind")
    a = ap.parse_args()
    key = os.environ.get("OWUI_ADMIN_KEY", "")
    if not key:
        sys.exit("OWUI_ADMIN_KEY ontbreekt")
    c = catalogus()
    sleutels = {m["sleutel"] for m in c["mogelijkheden"]}
    schrijft = not (a.dry_run or a.verify_only or a.terugdraaien)
    if schrijft and not a.kan.strip():   # Argus condition 3: no silent default that drops Word, PDF, Excel, PowerPoint and web
        sys.exit("FOUT: --kan is verplicht als er geschreven wordt (komma-lijst van sleutels uit content/kunnen.json, bijvoorbeeld "
                 "--kan schrijven,uitleg,quiz,word); er is geen standaardlijst")
    kan = set(x.strip() for x in a.kan.split(",") if x.strip()) if a.kan else set(c["nu_aan"])
    if kan - sleutels:
        sys.exit(f"onbekende sleutel(s): {sorted(kan - sleutels)}")
    groen = {z: groene_taken(a.groen, z) for z in ("volwassen", "kind")} if a.groen else None
    alle_profielen = od.profielen()
    modellen = modellen_van(a.model)
    api = od.Api(a.url, key, a.dry_run or a.verify_only)
    if not a.verify_only:
        geladen = toepassen(api, modellen, kan, a.terugdraaien, a.overschrijf, groen)
        if not a.dry_run and grants_terugcontrole(api, geladen):
            return 1
    if a.dry_run:
        return 0
    return verifieer(api, modellen, kan, a.terugdraaien, alle_profielen, groen)


if __name__ == "__main__":
    sys.exit(main())
