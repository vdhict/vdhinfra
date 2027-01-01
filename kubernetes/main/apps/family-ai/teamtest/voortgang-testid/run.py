# tsk-2026-11-28-202: one-off wrapper around owui-voortgang-test.py.
# Signs in with the Open WebUI admin seed of the Secret, runs install or rollback, signs out. The installer writes only
# the new function gezin_voortgang_test2 and the two test models and undoes model changes on install failure.
# Never prints the password or the token.
import importlib.util, json, os, signal, sys, time, urllib.error, urllib.request

URL = os.environ.get("OWUI_URL", "http://open-webui.family-ai.svc.cluster.local:8080")
JOB = os.environ.get("JOB_DIR", "/job")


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
    if actie not in ("install", "rollback"):
        stop("ACTION moet install of rollback zijn")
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
        if actie == "install" and mod.functie(api, mod.FID) is not None:
            stop(f"{mod.FID} bestaat al; niets gewijzigd")
        rc = mod.main([actie, "--url", URL])
    finally:
        try:
            api.call("GET", "/api/v1/auths/signout")
        except Exception:
            pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
