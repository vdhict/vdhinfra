#!/usr/bin/env python3
"""Offline tests for nas-cert-sync.py (tsk-2026-11-22-107). No NAS, no cluster, no secrets: a fake dsm.sh keeps DSM state
in a JSON file, a fake kubectl serves a throw-away self-signed chain, a fake pka-alert records calls.
Run: python3 -I hack/ops/test-nas-cert-sync.py"""
import base64
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(HERE, "nas-cert-sync.py")
FAKE_DSM = r'''#!/usr/bin/env python3
import json, os, sys
p = os.environ["FAKE_STATE"]; st = json.load(open(p)); a = sys.argv[1:]
def out(x): print(json.dumps(x))
def save(): json.dump(st, open(p, "w"))
if a[0] == "login":
    out({"login": "success" if st.get("login_ok", True) else "failed", "code": 400}); sys.exit(0 if st.get("login_ok", True) else 1)
if a[0] == "logout":
    out({"logout": True}); sys.exit(0)
if a[0] == "certimport":
    st["imports"] = st.get("imports", 0) + 1
    assert os.path.exists(os.path.join(a[1], "key.pem")) and a[3] == "true" and a[4] == st["cert"]["id"]
    if st.get("import_sticks", True):
        st["cert"]["valid_till"] = st["new_till"]
    save()
    if st.get("import_drops_reply", True):
        sys.exit(0)  # empty stdout like a restarted web server
    out({"success": True}); sys.exit(0)
if a[1] == "SYNO.Core.Certificate.CRT":
    out({"success": True, "data": {"certificates": [st["cert"]]}}); sys.exit(0)
out({"success": False, "error": {"code": 103}})
'''
FAKE_ALERT = '#!/bin/sh\necho "$@" >> "$FAKE_ALERT_LOG"\n'


def fmt(d):
    return d.strftime("%b %e %H:%M:%S %Y GMT")


def run(tmp, st, extra=(), kube="kubectl"):
    json.dump(st, open(os.path.join(tmp, "state.json"), "w"))
    log = os.path.join(tmp, "alert.log")
    open(log, "w").close()
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "FAKE_STATE": os.path.join(tmp, "state.json"),
           "FAKE_ALERT_LOG": log, "NAS_CERT_DSM": os.path.join(tmp, "dsm.sh"), "NAS_CERT_KUBECTL": os.path.join(tmp, kube),
           "NAS_CERT_ALERT": os.path.join(tmp, "alert"), "NAS_CERT_RETRY_S": "0"}
    p = subprocess.run([sys.executable, "-I", JOB, *extra], capture_output=True, text=True, env=env, timeout=120)
    return p.returncode, p.stdout + p.stderr, open(log).read(), json.load(open(os.path.join(tmp, "state.json")))


def main():
    tmp = tempfile.mkdtemp(prefix="test-nas-cert-sync.")
    os.system(f"openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout {tmp}/k.pem -out {tmp}/c.pem "
              f"-days 60 -subj /CN=test.invalid >/dev/null 2>&1")
    os.system(f"openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout {tmp}/k5.pem -out {tmp}/c5.pem "
              f"-days 5 -subj /CN=short.invalid >/dev/null 2>&1")
    chain = open(f"{tmp}/c.pem").read() * 2  # leaf + one 'intermediate'
    b64 = lambda s: base64.b64encode(s.encode()).decode()
    open(f"{tmp}/kubectl", "w").write("#!/bin/sh\ncase \"$*\" in *tls?.crt*) printf %s " + b64(chain) + " ;; *) printf %s " + b64(open(f"{tmp}/k.pem").read()) + " ;; esac\n")
    chain5 = open(f"{tmp}/c5.pem").read() * 2
    open(f"{tmp}/kubectl5", "w").write("#!/bin/sh\ncase \"$*\" in *tls?.crt*) printf %s " + b64(chain5) + " ;; *) printf %s " + b64(open(f"{tmp}/k5.pem").read()) + " ;; esac\n")
    os.chmod(f"{tmp}/kubectl5", 0o700)
    for n, body in (("dsm.sh", FAKE_DSM), ("alert", FAKE_ALERT)):
        open(f"{tmp}/{n}", "w").write(body)
    for n in ("dsm.sh", "kubectl", "alert"):
        os.chmod(f"{tmp}/{n}", 0o700)
    end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=60)
    end = end.replace(microsecond=0)
    # cluster cert notAfter as openssl reports it:
    c_end = subprocess.run(["openssl", "x509", "-in", f"{tmp}/c.pem", "-noout", "-enddate"], capture_output=True, text=True).stdout.strip().split("=", 1)[1]
    older = fmt(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=20)).replace("  ", " ")
    base = {"cert": {"id": "ABC123", "desc": "bluejungle wildcard (x)", "is_default": True, "valid_till": older, "services": [1, 2]}, "new_till": c_end}
    fails = []

    def check(name, cond, info=""):
        print(("ok   " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name + " " + info)

    rc, out, al, st = run(tmp, base, ["--dry-run"])
    check("dry-run: exit 0, would import, nothing written", rc == 0 and "WOULD import" in out and st.get("imports", 0) == 0, out)
    rc, out, al, st = run(tmp, base)
    check("newer cluster cert: imports once (dropped reply), readback ok, stamp", rc == 0 and st["imports"] == 1 and "imported:" in out and "--ok nas-cert-sync" in al, out + al)
    rc, out, al, st = run(tmp, dict(base, cert=dict(base["cert"], valid_till=c_end)))
    check("already current: no import, stamp", rc == 0 and st.get("imports", 0) == 0 and "--ok nas-cert-sync" in al, out)
    rc, out, al, st = run(tmp, dict(base, import_sticks=False))
    check("import that does not stick: exit 1 + alert", rc == 1 and "import not confirmed" in al, out + al)
    c5_end = subprocess.run(["openssl", "x509", "-in", f"{tmp}/c5.pem", "-noout", "-enddate"], capture_output=True, text=True).stdout.strip().split("=", 1)[1]
    rc, out, al, st = run(tmp, dict(base, cert=dict(base["cert"], valid_till=c5_end)), kube="kubectl5")
    check("DSM cert expiring soon and cluster cert not newer: exit 1 + alert, no import", rc == 1 and "about to expire" in al and st.get("imports", 0) == 0, out + al)
    rc, out, al, st = run(tmp, dict(base, login_ok=False))
    check("login failure: exit 2 + alert", rc == 2 and "login failed" in al, out + al)
    rc, out, al, st = run(tmp, dict(base, cert=dict(base["cert"], desc="other")))
    check("no marker cert: exit 1 + alert", rc == 1 and "NAS cert sync failed" in al, out + al)
    secrets = open(f"{tmp}/k.pem").read().splitlines()[1]
    check("no key material in any output", all(secrets not in x for x in (out, al)))
    print("FAILED: " + "; ".join(fails) if fails else "all passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
