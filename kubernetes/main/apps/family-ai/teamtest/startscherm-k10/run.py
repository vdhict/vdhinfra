import json
import os
import time
from urllib import error, request

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
MODELS = ("hermes-agent-profiel-2", "hermes-agent-profiel-3")
FIELDS = ("id", "name", "base_model_id", "meta", "params", "is_active")

# Pre-change copy for MODUS=terug, in display order.
OUD = [
    {"content": "Wat kun je allemaal voor me doen? Vertel kort wat wel en wat nog niet kan, met een voorbeeld bij elk ding dat wel kan.",
     "title": ["Wat kun je allemaal?", "Eerlijk: wat wel en nog niet kan"]},
    {"content": "Ik stuur je zo een foto van een opgave. Geef me eerst alleen een hint, niet het antwoord.",
     "title": ["Hulp bij een opgave", "Foto erbij, eerst alleen een hint"]},
    {"content": "Overhoor me over mijn lesstof: 5 vragen, een tegelijk, en zeg wat ik fout doe.",
     "title": ["Overhoor me", "Met je eigen lesstof, een vraag per keer"]},
    {"content": "Maak een oefenblad met 10 sommen zoals deze, met de antwoorden apart, zodat ik het als PDF kan downloaden en printen:\n\n",
     "title": ["Een oefenblad om te printen", "Sommen met de antwoorden apart"]},
    {"content": "Leg uit hoe een zwart gat werkt alsof ik 10 ben, en daarna alsof ik op de universiteit zit.",
     "title": ["Uitleg op jouw niveau", "Eerst eenvoudig, dan voor de universiteit"]},
    {"content": "Maak een quiz van 10 vragen over de geschiedenis van het WK voetbal voor ons gezin, met de antwoorden apart.",
     "title": ["Een quiz voor thuis", "Met de antwoorden apart"]},
    {"content": "Help me met een presentatie van vijf dia's voor een spreekbeurt. Ik vertel je het onderwerp en jij maakt een plan met een dia per kopje, zodat ik het als PowerPoint kan downloaden.",
     "title": ["Een presentatie maken", "Voor een spreekbeurt, een dia per kopje"]},
    {"content": "Zoek op hoe een vulkaan ontstaat en noem je bronnen, zodat ik ze zelf kan nalezen.",
     "title": ["Zoek het uit, met bron", "Controleer wat je vindt"]},
]
NIEUW = OUD + [
    {"content": "Zoek op hoe laat de zon morgen opkomt en ondergaat in Nederland en zeg waar je dat gevonden hebt.",
     "title": ["Hoe laat gaat de zon onder?", "Zoekt het nu op internet"]},
]

def report(result, klass, status=1):
    print(json.dumps({"probe_run": {"result": result, "class": klass}, "probe_exit": status}), flush=True)
    return status

def call(path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = request.Request(URL + "/api/v1/" + path, data=data, headers=headers)
    with request.urlopen(req, timeout=30) as response:
        return json.load(response)

def signin():
    login = {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}
    for attempt in range(20):
        try:
            return call("auths/signin", login)["token"]
        except OSError as exc:
            if isinstance(exc, error.HTTPError) or attempt == 19:
                raise
            time.sleep(3)

def grants(model):
    return sorted((g["principal_type"], g["principal_id"], g["permission"]) for g in model.get("access_grants") or [])

def main():
    target = {"zet": NIEUW, "terug": OUD}[os.environ["MODUS"]]
    token = signin()

    def read(mid):
        return call("models/model?id=" + mid, token=token)

    def write(path, data):
        try:
            call("models/model/" + path, data, token)
            return True
        except Exception:
            return False  # Read back even on error. The server may have applied the write.

    before = {mid: read(mid) for mid in MODELS}
    for mid, model in before.items():
        if not model or model.get("id") != mid:
            return report("stopped", "model_missing")
        if (model.get("meta") or {}).get("suggestion_prompts") not in (OUD, NIEUW):
            return report("stopped", "unexpected_tiles")
        if not isinstance(model.get("access_grants"), list) or not all(key in model for key in FIELDS):
            return report("stopped", "incomplete_model")

    original_grants = {mid: grants(model) for mid, model in before.items()}
    for mid, model in before.items():
        if model["meta"]["suggestion_prompts"] == target:
            continue
        expected = {key: model[key] for key in FIELDS}
        expected["meta"] = dict(model["meta"], suggestion_prompts=target)
        access = {"id": mid, "access_grants": model["access_grants"]}
        ok = write("update", {**expected, **access})
        after = read(mid)
        matches = all(key in after and after[key] == expected[key] for key in FIELDS)
        if grants(after) != original_grants[mid]:
            write("access/update", access)
            try:
                restored = grants(read(mid)) == original_grants[mid]
            except Exception:
                restored = False
            return report("grants_restored" if restored else "restore_failed", "models")
        if not ok or not matches:
            return report("stopped", "update_failed")
    return report("result", "pass", 0)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(report("stopped", "request_failed"))
