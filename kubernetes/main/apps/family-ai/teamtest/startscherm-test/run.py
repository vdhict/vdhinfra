# tsk-2026-11-28-203: one-off Job, the two TEST models only: start tiles and the block WAT JE KUNT.
# The writing is done by bin/owui-startscherm of the family chat repository (owui_startscherm.py here, verbatim).
# Steps: sign in, look, dry run, apply (MODUS=zet) or remove (MODUS=terug), verify, print the way back.
# Prints only code words and numbers in the probe_run shape that the family log filter lets through. Never model text,
# token, password, ids. All output of the tool is swallowed and only counted: it can quote a response body.
import contextlib, importlib.util, io, json, os, re, sys, time, urllib.error, urllib.request
from pathlib import Path

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
# Fixed in code, not from the environment: this Job never touches another model.
MODELLEN = {"hermes-agent-profiel-test": ("Test", "volwassene"), "hermes-agent-profiel-test-kind": ("Test", "kind")}
KORT = {"hermes-agent-profiel-test": "volwassen", "hermes-agent-profiel-test-kind": "kind"}


class Fout(Exception):
    """A fixed error type, safe to print."""


def say(name, klass, number=0):
    """One line for the read gate: two code words and a number, nothing else."""
    print(json.dumps({"probe_run": {"result": name, "class": str(klass)}, "probe_exit": int(number)}), flush=True)


def soort(e):
    if isinstance(e, Fout):
        return str(e)
    if isinstance(e, SystemExit):   # the tool stops with a message that may hold a response body: only a code leaves
        t = str(e)
        m = re.search(r"API-fout (\d{3})", t)
        if m:
            return f"api_{m.group(1)}"
        if "bestaat niet" in t:
            return "model_missing"
        if "niet van dit script" in t:
            return "foreign_tiles"
        return "tool_stopped"
    if isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError):
        return "timeout"
    if isinstance(e, (urllib.error.URLError, OSError)):
        return "network"
    return "bad_response"


def signin():
    body = json.dumps({"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}).encode()
    for _ in range(20):
        try:
            req = urllib.request.Request(URL + "/api/v1/auths/signin", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)["token"]
        except urllib.error.HTTPError as e:
            raise Fout(f"signin_http_{e.code}")
        except (urllib.error.URLError, OSError):
            time.sleep(3)   # the network policy of this Job can lag behind the pod
    raise Fout("unreachable")


def laad_tool():
    pad = Path(__file__).resolve().parent / "bin" / "owui_startscherm.py"
    spec = importlib.util.spec_from_file_location("owui_startscherm", pad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stil(fn, *args):
    """Run a tool function with its output swallowed; returns (result, lines it printed)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        uit = fn(*args)
    return uit, buf.getvalue().splitlines()


def lees(api, tool):
    """The two test models as they are now."""
    uit = {}
    for mid in MODELLEN:
        m = api.call("GET", f"/api/v1/models/model?id={mid}")
        if not m:
            raise Fout("model_missing")
        uit[mid] = m
    return uit


def tegels_van(m):
    return (m.get("meta") or {}).get("suggestion_prompts") or []


def tekst_van(m):
    return (m.get("params") or {}).get("system") or ""


def rest_van(tool, m):
    """Everything this Job must leave alone."""
    meta = {k: v for k, v in (m.get("meta") or {}).items() if k != "suggestion_prompts"}
    params = {k: v for k, v in (m.get("params") or {}).items() if k != "system"}
    return json.dumps([m.get("name"), m.get("base_model_id"), m.get("is_active"), meta, params,
                       tool.zonder_blok(tekst_van(m)).strip("\n"), tool.od.grants(m)], sort_keys=True, default=str)


def anderen(api, tool):
    """How many models outside the two test models carry tiles or the block."""
    alle = {m["id"]: m for m in (api.call("GET", "/api/v1/models/export") or []) + (api.call("GET", "/api/v1/models/base") or [])}
    return sum(1 for mid, m in alle.items() if mid not in MODELLEN and (tegels_van(m) or tool.BEGIN in tekst_van(m)))


def toon(fase, tool, modellen):
    for mid, m in modellen.items():
        say(f"{fase}_tiles", KORT[mid], len(tegels_van(m)))
        say(f"{fase}_block", KORT[mid], int(tool.BEGIN in tekst_van(m)))
        say(f"{fase}_grants", KORT[mid], len(tool.od.grants(m)))


def main():
    modus = os.environ.get("MODUS", "")
    if modus not in ("zet", "terug"):
        raise Fout("bad_mode")
    terug = modus == "terug"
    tool = laad_tool()
    kan = set(x for x in os.environ.get("KAN", "").split(",") if x)
    if not kan or kan - {m["sleutel"] for m in tool.catalogus()["mogelijkheden"]}:
        raise Fout("bad_keys")
    token = signin()
    api = tool.od.Api(URL, token, False)
    droog = tool.od.Api(URL, token, True)

    voor = lees(api, tool)
    buiten_voor = anderen(api, tool)
    toon("before", tool, voor)
    say("before_outside", "carriers", buiten_voor)

    # dry run: the tool reads and builds everything and writes nothing
    _, regels = stil(tool.toepassen, droog, MODELLEN, kan, terug)
    say("dry_run", "writes", sum(r.startswith("DRY ") for r in regels))
    for mid, (naam, rol) in MODELLEN.items():
        z, m = tool.SOORT[rol], voor[mid]
        wil_tegels = [] if terug else tool.tegels(z, kan)
        wil_tekst = tool.zonder_blok(tekst_van(m)) if terug else tool.met_blok(tekst_van(m), tool.blok(naam, z, kan))
        say("dry_tiles", KORT[mid], len(wil_tegels))
        say("dry_changes", KORT[mid], int(tegels_van(m) != wil_tegels) + int(tekst_van(m) != wil_tekst))

    geladen, _ = stil(tool.toepassen, api, MODELLEN, kan, terug)
    say("applied", modus, len(geladen))
    hersteld, _ = stil(tool.grants_terugcontrole, api, geladen)
    say("grants_restored", "models", hersteld)
    code, regels = stil(tool.verifieer, api, MODELLEN, kan, terug, {})
    say("verify", "errors", sum(r.startswith("FOUT") for r in regels))

    na = lees(api, tool)
    toon("after", tool, na)
    anders = sum(rest_van(tool, voor[mid]) != rest_van(tool, na[mid]) for mid in MODELLEN)
    say("untouched_fields", "differences", anders)
    buiten_na = anderen(api, tool)
    say("after_outside", "carriers", buiten_na)
    goed = not (hersteld or code or anders or buiten_na != buiten_voor)
    say("way_back", "set_MODUS_terug_new_job_name", 0)
    say("result", "pass" if goed else "fail", 0 if goed else 1)
    return 0 if goed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BaseException as e:   # no traceback: it could quote model text
        if isinstance(e, SystemExit) and isinstance(e.code, int):
            raise
        say("stopped", soort(e), 1)
        say("way_back", "set_MODUS_terug_new_job_name", 0)
        sys.exit(1)
