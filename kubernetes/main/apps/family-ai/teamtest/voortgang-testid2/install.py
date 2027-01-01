# Open WebUI 0.11.4 utils/filter.py get_model_filter_ids runs a filter only if global or
# listed in the model's meta.filterIds. After rollback neither applies, so leaving it active
# is inert. A new attempt uses a new id.
import json, os, signal, sys, time, urllib.error, urllib.request
from pathlib import Path

FID, OUD, BASIS = "gezin_voortgang_test2", "gezin_voortgang_test", "gezin_voortgang"
TEST = ("hermes-agent-profiel-test", "hermes-agent-profiel-test-kind")
ACTION = os.environ.get("ACTION")
URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080") + "/api/v1/"
FUNC = "functions/id/" + FID
UPDATE = "models/model/update"
HEADERS = {"Content-Type": "application/json"}

def api(path, body=None):
    if body is not None and path != "auths/signin":
        create = path == "functions/create" and body.get("id") == FID and "is_global" not in body
        toggle = path == FUNC + "/toggle"
        model = path == UPDATE and body.get("id") in TEST
        if "access_grants" in body or not (model or (ACTION == "install" and (create or toggle))):
            raise SystemExit("Write refused")
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(URL + path, data, HEADERS), timeout=30) as r:
        return json.loads(r.read() or b"null")

def signin():
    body = {"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}
    for _ in range(20):
        try:
            HEADERS["Authorization"] = "Bearer " + api("auths/signin", body)["token"]
            return
        except urllib.error.HTTPError:
            raise SystemExit("Sign-in refused")
        except OSError:
            time.sleep(3)
    raise SystemExit("Open WebUI unreachable")

def models():
    result = {}
    for m in api("models/export") + api("models/base"):
        if m["id"] in TEST:
            m.pop("updated_at", None)  # server timestamp on update
        if result.setdefault(m["id"], m) != m:
            raise SystemExit("Conflicting model records")
    return result

def replace(m, install):
    ids = m["meta"]["filterIds"]
    old, new = (OUD, FID) if install else (FID, OUD)
    if not install and isinstance(ids, list) and ids.count(OUD) == 1 and FID not in ids:
        return False
    if not isinstance(ids, list) or ids.count(old) != 1 or new in ids or (install and BASIS in ids):
        raise SystemExit("Unexpected filters")
    ids[ids.index(old)] = new
    return True

def activate():
    functions = api("functions/")
    if not isinstance(functions, list) or any(f["id"] == FID for f in functions):
        raise SystemExit("Cannot confirm function is absent")
    code = Path(__file__).with_name("voortgang.py").read_text(encoding="utf-8")
    api("functions/create", {"id": FID, "name": "Gezin voortgang test 2", "content": code, "meta": {}})
    for active in (False, True):
        if active:
            api(FUNC + "/toggle", {})
        f = api(FUNC)
        if (f["id"] != FID or f["is_global"] is not False or
                f["is_active"] is not active or f["content"] != code):
            raise SystemExit("Unexpected function readback")

def run():
    attempted = False

    def update(mid, install):
        nonlocal attempted
        # A concurrent admin edit between read and write can be overwritten (TEST models only).
        m = models()[mid]
        if replace(m, install):
            body = {k: m[k] for k in ("id", "name", "base_model_id", "params", "meta", "is_active") if k in m}
            # Let an in-flight POST finish before SIGTERM triggers the recovery reads.
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
            try:
                attempted = True
                api(UPDATE, body)
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    install = ACTION == "install"
    signin()
    try:
        expected = models()
        for mid, m in expected.items():
            if mid not in TEST and FID in ((m.get("meta") or {}).get("filterIds") or []):
                raise SystemExit("Function on another model")
        for mid in TEST:
            replace(expected[mid], install)
        if install:
            activate()
        for mid in TEST:
            update(mid, install)
        if models() != expected:
            raise SystemExit("Unexpected model readback")
        api("auths/signout")
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if attempted:
            for mid in TEST:
                try:
                    update(mid, False)
                except (Exception, SystemExit):
                    print("Restore failed for", mid, file=sys.stderr)
        api("auths/signout")
        raise


if __name__ == "__main__":
    if ACTION not in ("install", "rollback"):
        sys.exit("Invalid ACTION")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("SIGTERM"))
    try:
        run()
    except Exception as e:
        sys.exit("Job failed: " + type(e).__name__)
