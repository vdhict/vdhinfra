#!/usr/bin/env python3
"""tsk-2026-11-22-107 - keep the DSM certificate of VDHNAS01 equal to the cluster wildcard `*.bluejungle.net`.

Why: DSM's own Let's Encrypt certificate (cloudnas.vdh-ict.nl) could not renew (port forward is off) and expired
2027-01-17. The cluster already has a cert-manager wildcard (DNS-01, secret network/bluejungle-net-production-tls) that
renews itself; this job copies a renewed wildcard into DSM, so DSM never needs a port to the outside.

What it does (daily, idempotent):
  - reads the cluster secret (cert + key + chain) into a 0700 temp dir; checks key matches cert; never prints key material;
  - logs in to DSM as atlas-ops through hack/ops/chg-2026-10-21-001-dsm.sh, lists certificates, finds the one whose
    description starts with MARKER;
  - cluster cert newer than the DSM one (notAfter more than 1 h later): imports it over the same DSM id as default
    (DSM keeps the service assignment; the import restarts the DSM web server, so a dropped reply is expected),
    re-logs in and reads back valid_till;
  - DSM cert expiring within WARN_DAYS while the cluster cert is not newer: alert (the cluster side is stuck).
Exit 0 = DSM cert is current (or was just made current); 1 = failure (alert); 2 = login failed (alert).
Alerts go through pka-alert (silent 23:00-07:00, AGR-074); `--ok nas-cert-sync` stamps the heartbeat on success.

usage:  nas-cert-sync.py --dry-run | nas-cert-sync.py [--no-alert]
Env (tests only): NAS_CERT_DSM, NAS_CERT_KUBECTL, NAS_CERT_ALERT, NAS_CERT_RETRY_S.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DSM = os.environ.get("NAS_CERT_DSM") or os.path.join(HERE, "chg-2026-10-21-001-dsm.sh")
KUBECTL = os.environ.get("NAS_CERT_KUBECTL") or "kubectl"
WIRE = "nas-cert-sync"
MARKER = "bluejungle wildcard"
DESC = "bluejungle wildcard (cluster, tsk-2026-11-22-107)"
SECRET_NS, SECRET = "network", "bluejungle-net-production-tls"
SLACK = dt.timedelta(hours=1)
WARN_DAYS = 14
ERR_RE = re.compile(r"^(mise ERROR |error: |Error from server|Unable to connect|E\d{4} |curl: \(\d+\)|ssh: |"
                    r"[A-Za-z_.]*(Error|Exception|StopIteration)\b)")


def err_tail(text, n=3):
    keep = [ln.strip()[:200] for ln in (text or "").splitlines() if ERR_RE.match(ln.strip())]
    return " | ".join(keep[-n:])


def _dsm(*args, timeout=180):
    """Never raises: timeout, empty or non-JSON reply becomes success=false (a cert import drops the reply)."""
    try:
        p = subprocess.run([DSM, *args], capture_output=True, text=True, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"dsm.sh {type(e).__name__}"}
    try:
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {"success": False, "error": f"no json (rc={p.returncode})"}
    r = r if isinstance(r, dict) else {"success": False, "error": "reply is not an object"}
    if p.returncode != 0 and err_tail(p.stderr):
        r["stderr"] = err_tail(p.stderr)
    return r


def login():
    r = _dsm("login")
    if r.get("login") != "success":
        time.sleep(float(os.environ.get("NAS_CERT_RETRY_S", "31")))  # DSM refuses a TOTP code used twice
        r = _dsm("login")
    return r


def parse_dsm_time(s):
    """'Mar  1 02:08:58 2027 GMT' -> aware datetime"""
    return dt.datetime.strptime(" ".join(s.split()), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)


def openssl(*args, stdin=None):
    return subprocess.run(["openssl", *args], input=stdin, capture_output=True, text=True, timeout=30)


def fetch_cluster_cert(workdir):
    """Write key.pem / leaf.pem / chain.pem (0600) in workdir; return notAfter. Raises RuntimeError without key material."""
    def get(field):
        p = subprocess.run([KUBECTL, "-n", SECRET_NS, "get", "secret", SECRET, "-o", "jsonpath={.data.%s}" % field.replace(".", "\\.")],
                           capture_output=True, text=True, timeout=60)
        if p.returncode != 0 or not p.stdout:
            raise RuntimeError(f"kubectl get secret failed: {err_tail(p.stderr) or 'empty'}")
        import base64
        return base64.b64decode(p.stdout).decode()
    full, key = get("tls.crt"), get("tls.key")
    certs = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----\n?", full, re.S)
    if len(certs) < 2:
        raise RuntimeError("cluster secret has no chain")
    for name, body in (("key.pem", key), ("leaf.pem", certs[0]), ("chain.pem", "".join(certs[1:]))):
        fd = os.open(os.path.join(workdir, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(body if body.endswith("\n") else body + "\n")
    a = openssl("sha256", stdin=openssl("x509", "-in", os.path.join(workdir, "leaf.pem"), "-noout", "-pubkey").stdout).stdout
    b = openssl("sha256", stdin=openssl("pkey", "-in", os.path.join(workdir, "key.pem"), "-pubout").stdout).stdout
    if not a or a != b:
        raise RuntimeError("cluster key does not match cluster cert")
    end = openssl("x509", "-in", os.path.join(workdir, "leaf.pem"), "-noout", "-enddate").stdout.strip()
    if not end.startswith("notAfter="):
        raise RuntimeError("cannot read cluster cert notAfter")
    return parse_dsm_time(end.split("=", 1)[1])


def dsm_cert():
    r = _dsm("call", "SYNO.Core.Certificate.CRT", "1", "list")
    certs = (r.get("data") or {}).get("certificates") if r.get("success") else None
    if not isinstance(certs, list):
        return None, f"list failed {r.get('error')}"
    for c in certs:
        if str(c.get("desc", "")).startswith(MARKER):
            return c, None
    return None, "no DSM certificate with the wildcard marker (first import is manual: see runbook)"


def alert(title, body):
    exe = os.environ.get("NAS_CERT_ALERT") or shutil.which("pka-alert") or os.path.expanduser("~/pka-alert/bin/pka-alert")
    if os.access(exe, os.X_OK):
        subprocess.run([exe, WIRE, title, body], timeout=60, check=False)
    else:
        print(f"ALERT-ROUTE-MISSING {title}: {body}")


def ok_stamp():
    exe = os.environ.get("NAS_CERT_ALERT") or shutil.which("pka-alert") or os.path.expanduser("~/pka-alert/bin/pka-alert")
    if os.access(exe, os.X_OK):
        subprocess.run([exe, "--ok", WIRE], timeout=60, check=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-alert", action="store_true")
    a = ap.parse_args()
    quiet = a.dry_run or a.no_alert
    now = dt.datetime.now(dt.timezone.utc)
    print(f"{now:%Y-%m-%dT%H:%M:%SZ} {WIRE} {'DRY-RUN' if a.dry_run else 'RUN'}")
    work = tempfile.mkdtemp(prefix="nas-cert-sync.")
    os.chmod(work, 0o700)
    try:
        try:
            cluster_end = fetch_cluster_cert(work)
        except RuntimeError as e:
            print(f"FAIL cluster side: {e}")
            if not quiet:
                alert("NAS cert sync: cluster cert unreadable", str(e)[:200])
            return 1
        print(f"cluster wildcard notAfter {cluster_end:%Y-%m-%d %H:%M}Z")
        r = login()
        if r.get("login") != "success":
            print(f"FAIL login code={r.get('code')} error={r.get('error')} stderr={r.get('stderr') or '-'}")
            if not quiet:
                alert("NAS cert sync: DSM login failed", "certificate not checked")
            return 2
        try:
            cert, err = dsm_cert()
            if err:
                print(f"FAIL {err}")
                if not quiet:
                    alert("NAS cert sync failed", err[:200])
                return 1
            dsm_end = parse_dsm_time(cert["valid_till"])
            print(f"DSM cert {cert['id']} valid_till {dsm_end:%Y-%m-%d %H:%M}Z, services {len(cert.get('services') or [])}")
            if cluster_end <= dsm_end + SLACK:
                left = (dsm_end - now).days
                if left < WARN_DAYS:
                    msg = f"DSM cert expires in {left} d and the cluster wildcard is not newer (renewal stuck?)"
                    print(f"FAIL {msg}")
                    if not quiet:
                        alert("NAS cert sync: certificate about to expire", msg)
                    return 1
                print("current: nothing to do")
                if not quiet:
                    ok_stamp()
                return 0
            if a.dry_run:
                print(f"WOULD import cluster cert over DSM id {cert['id']} (as default)")
                return 0
            # import restarts the DSM web server: the reply is allowed to be lost; the readback below is the proof
            r = _dsm("certimport", work, DESC, "true", cert["id"])
            print(f"import reply success={r.get('success')} error={r.get('error')}")
            time.sleep(float(os.environ.get("NAS_CERT_RETRY_S", "31")))
        finally:
            _dsm("logout")
        r = login()
        if r.get("login") != "success":
            print("FAIL readback login")
            if not quiet:
                alert("NAS cert sync: readback login failed", "import may or may not have worked")
            return 2
        try:
            cert2, err = dsm_cert()
        finally:
            _dsm("logout")
        if err or abs((parse_dsm_time(cert2["valid_till"]) - cluster_end).total_seconds()) > 3600:
            msg = err or f"valid_till after import {cert2['valid_till']} != cluster {cluster_end:%Y-%m-%d}"
            print(f"FAIL readback: {msg}")
            if not quiet:
                alert("NAS cert sync: import not confirmed", msg[:200])
            return 1
        print(f"imported: DSM cert {cert2['id']} now valid_till {cert2['valid_till']}, services {len(cert2.get('services') or [])}")
        if not quiet:
            ok_stamp()
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def guarded_main():
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001
        print(f"FAIL unexpected {type(e).__name__}")
        if "--dry-run" not in sys.argv and "--no-alert" not in sys.argv:
            try:
                alert("NAS cert sync crashed", f"{type(e).__name__} (see log; tsk-2026-11-22-107)")
            except Exception:  # noqa: BLE001
                print("ALERT-ROUTE-FAILED")
        return 1


if __name__ == "__main__":
    sys.exit(guarded_main())
