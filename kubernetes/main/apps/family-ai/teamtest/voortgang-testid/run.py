# tsk-2026-11-28-202: one-off wrapper around owui-voortgang-test.py (family-ai-cluster 30980a8, copied unchanged).
# voortgang.py is family-ai-cluster 63e7c93 (F10: Dutch error and wait sentence, repeated progress line).
# Signs in with the Open WebUI admin seed of the Secret, runs install, update or rollback, signs out. The installer writes only
# the function gezin_voortgang_test and the two test models and undoes its own changes on any failure.
# Never prints the password or the token. The STATE line (filter ids of the two test models) is the input for a rollback.
import importlib.util, json, os, signal, sys, time, urllib.error, urllib.request

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
JOB = os.environ.get("JOB_DIR", "/job")
STATE = os.environ.get("STATE_FILE", "/tmp/voortgang-testid.json")


def stop(tekst):
    print("FOUT:", tekst, flush=True)
    sys.exit(1)


def signin():
    body = json.dumps({"email": os.environ["WEBUI_ADMIN_EMAIL"], "password": os.environ["WEBUI_ADMIN_PASSWORD"]}).encode()
    for poging in range(20):
        try:
            req = urllib.request.Request(URL + "/api/v1/auths/signin", method="POST", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)["token"]
        except urllib.error.HTTPError as e:
            stop(f"aanmelden geweigerd ({e.code}); niets gewijzigd")
        except (urllib.error.URLError, OSError):
            time.sleep(3)   # the network policy of this Job can lag behind the pod
    stop("Open WebUI niet bereikbaar; niets gewijzigd")


def main():
    actie = os.environ.get("ACTION", "")
    if actie not in ("install", "update", "rollback"):
        stop("ACTION moet install, update of rollback zijn")
    spec = importlib.util.spec_from_file_location("installer", os.path.join(JOB, "bin", "owui-voortgang-test.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit("SIGTERM")   # BaseException: the installer undoes its own changes

    signal.signal(signal.SIGTERM, term)
    os.environ["OWUI_ADMIN_KEY"] = token = signin()
    api = mod.Api(URL, token)
    try:
        if actie == "install":
            if mod.functie(api, mod.FID) is not None:
                stop(f"{mod.FID} bestaat al; niets gewijzigd")
            modellen = mod.modellen(api)
            filters = {m: mod.ids(modellen[m]) for m in mod.TEST if m in modellen}
            print("STATE " + json.dumps({"functie": None, "filters": filters}), flush=True)
        elif actie == "update":
            if mod.functie(api, mod.FID) is None:
                stop(f"{mod.FID} bestaat niet; niets gewijzigd")
            modellen = mod.modellen(api)
            for mid in mod.TEST:
                if mid not in modellen:
                    stop(f"testmodel {mid} ontbreekt; niets gewijzigd")
                ids = mod.ids(modellen[mid])
                if ids != [i for i in ids if i not in (mod.OUD, mod.FID)] + [mod.FID]:
                    stop(f"testmodel {mid} heeft afwijkende filters; niets gewijzigd")
            # Neither install nor its undo may write filters if they change after this check.
            mod.zet_filters = lambda api, mid, wanted: None
            actie = "install"
        else:
            with open(STATE, "w", encoding="utf-8") as h:
                json.dump(json.loads(os.environ["ROLLBACK_STATE"]), h)
        rc = mod.main([actie, "--url", URL, "--state", STATE])
    finally:
        try:
            api.call("GET", "/api/v1/auths/signout")
        except Exception:
            pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
