#!/usr/bin/env python3
"""The NAS proof of the lock server with throwaway keys (card tsk-2026-12-21-122, Argus M1, M4, clock).

No cluster key, no cluster certificate and no real credential: everything here is made for the proof and
thrown away. Nothing secret is printed.

    nas_proef.py prepare DIR --host NAS_IP     on the Mini: throwaway certificate, signing key and slim credential
    nas_proef.py rights PATH...                on the NAS: mode bits, owner, DSM ACL and what the server says (M4)
    nas_proef.py measure DIR --url https://NAS_IP:9443     from the Mini: clock, and a real read under a flood (M1)

Needs OpenSSL (not LibreSSL) and Python 3.9. Exit 0 = passed.
"""
from __future__ import annotations

import argparse
import base64
import email.utils
import http.client
import json
import os
import secrets
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

import nas_cas

ISSUER, NAMESPACE, ACCOUNT = "ha-altijd-proef", "home-automation", "home-assistant"
UID = "00000000-0000-4000-8000-000000000122"
CLOCK_LIMIT_S = 30   # the server allows 60 s; half of it is the limit of this proof


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _openssl(*args, data=None) -> bytes:
    return subprocess.run(["openssl", *args], input=data, check=True, capture_output=True, timeout=60).stdout


def _write(path: str, text: str, mode: int):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def prepare(directory: str, host: str):
    os.mkdir(directory, 0o700)   # never into an existing directory
    pubkeys = os.path.join(directory, "pubkeys")
    os.mkdir(pubkeys, 0o755)
    os.chmod(pubkeys, 0o755)
    cert, key, signer = (os.path.join(directory, n) for n in ("tls.crt", "tls.key", "signer.key"))
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "7", "-subj", "/CN=ha-altijd-proef",
             "-addext", "subjectAltName=%s:%s" % ("IP" if host.replace(".", "").isdigit() else "DNS", host),
             "-keyout", key, "-out", cert)
    os.chmod(key, 0o600)
    _openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", signer)
    os.chmod(signer, 0o600)
    pub = os.path.join(pubkeys, "proef.pem")
    _openssl("pkey", "-in", signer, "-pubout", "-out", pub)
    os.chmod(pub, 0o644)
    _write(os.path.join(directory, "tokens.json"), json.dumps({"slim": secrets.token_urlsafe(32)}), 0o600)
    print("made in %s: copy tls.crt, tls.key, tokens.json and pubkeys/ to the NAS; signer.key stays here" % directory)


def pod_credential(signer: str, now: float) -> str:
    claims = {"iss": ISSUER, "aud": [nas_cas.POD_AUDIENCE], "iat": int(now), "nbf": int(now), "exp": int(now) + 3600,
              "kubernetes.io": {"namespace": NAMESPACE, "serviceaccount": {"name": ACCOUNT}, "pod": {"uid": UID}}}
    signed = _b64(b'{"alg":"RS256","typ":"JWT"}') + "." + _b64(json.dumps(claims).encode())
    return signed + "." + _b64(_openssl("dgst", "-sha256", "-sign", signer, data=signed.encode()))


def rights(paths) -> int:
    bad = 0
    print("python %s; %s" % (sys.version.split()[0], _openssl("version").decode().strip()))
    print("volumes: %s" % " ".join(sorted("/" + n for n in os.listdir("/") if n.startswith("volume"))))
    for p in paths:
        st = os.stat(p)
        print("%s mode %o uid %d device %d source %s" % (p, stat.S_IMODE(st.st_mode), st.st_uid, st.st_dev,
                                                         nas_cas._source(p)))
        if os.path.exists(nas_cas.SYNOACL):
            r = subprocess.run([nas_cas.SYNOACL, "-get", p], capture_output=True, text=True, errors="replace",
                               timeout=10)
            print("  synoacltool rc %d: %s" % (r.returncode, (r.stdout + r.stderr).strip()))
        else:
            print("  no synoacltool here")
        try:
            nas_cas._no_dsm_acl(p)
            if st.st_mode & 0o022:
                raise PermissionError("writable by group or others")
            print("  accepted")
        except (OSError, subprocess.SubprocessError) as e:
            bad = 1
            print("  refused: %s" % e)
    return bad


def measure(directory: str, url: str, floods: int = 16, tries: int = 20) -> int:
    u = urllib.parse.urlsplit(url)
    ctx = ssl.create_default_context(cafile=os.path.join(directory, "tls.crt"))

    def request(method, path, bearer=None, body=None, headers=None):
        c = http.client.HTTPSConnection(u.hostname, u.port, timeout=nas_cas.CLIENT_TIMEOUT_S, context=ctx)
        try:
            h = dict(headers or {})
            if bearer:
                h["Authorization"] = "Bearer " + bearer
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            return r.status, r.getheader("Date"), r.read(65536)
        finally:
            c.close()

    before = time.time()
    status, date, _ = request("GET", "/metrics")
    after = time.time()
    offset = email.utils.parsedate_to_datetime(date).timestamp() + 0.5 - (before + after) / 2
    print("clock: NAS minus here about %+.1f s (limit %d)" % (offset, CLOCK_LIMIT_S))
    failed = abs(offset) > CLOCK_LIMIT_S

    with open(os.path.join(directory, "tokens.json")) as f:
        slim = json.load(f)["slim"]
    status, _, body = request("GET", nas_cas.PATH, slim)
    if status != 200:
        print("FAIL: read as slim answers %d" % status)
        return 1
    if json.loads(body)["seq"] == 0:   # the first record, free
        first = json.dumps({"owner": nas_cas.FREE, "fence": 0, "beat": 0, "ttl_s": 45.0, "prev": ""})
        status = request("PUT", nas_cas.PATH, slim, first, {"If-None-Match": "*"})[0]
        print("first free record: %d" % status)
        failed |= status != 200

    real = pod_credential(os.path.join(directory, "signer.key"), time.time())
    forged = real[:real.rindex(".") + 1] + "A" * 342
    stop, reading = threading.Event(), threading.Event()
    answers = [0] * floods
    accepted = []   # any answer to a forged credential other than 401, at any time

    def flood(i):
        while not stop.is_set():
            try:
                status = request("GET", nas_cas.PATH, forged)[0]
                if status != 401:
                    accepted.append(status)
                if reading.is_set():
                    answers[i] += 1
            except (OSError, http.client.HTTPException):
                time.sleep(0.1)

    def real_reads():
        ok, worst = 0, 0.0
        reading.set()
        for _ in range(tries):
            start = time.monotonic()
            try:
                ok += request("GET", nas_cas.PATH, real)[0] == 200
            except (OSError, http.client.HTTPException):
                pass
            worst = max(worst, time.monotonic() - start)
        reading.clear()
        print("  real read accepted %d of %d, slowest %.2f s" % (ok, tries, worst))
        return ok == tries

    print("without flood:")
    failed |= not real_reads()
    threads = [threading.Thread(target=flood, args=(i,), daemon=True) for i in range(floods)]
    for t in threads:
        t.start()
    time.sleep(1)
    print("with %d connections of forged credentials:" % floods)
    try:
        failed |= not real_reads()
    finally:
        stop.set()
        for t in threads:
            t.join(10)
    print("  forged requests answered: %d, per connection %s" % (sum(answers), answers))
    failed |= not answers or not all(answers)
    print("  forged requests not refused with 401: %d %s" % (len(accepted), sorted(set(accepted))))
    failed |= bool(accepted)
    print(request("GET", "/metrics")[2].decode().strip())
    print("FAILED" if failed else "PASSED")
    return 1 if failed else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("prepare")
    a.add_argument("dir")
    a.add_argument("--host", required=True)
    a = sub.add_parser("rights")
    a.add_argument("paths", nargs="+")
    a = sub.add_parser("measure")
    a.add_argument("dir")
    a.add_argument("--url", required=True)
    args = p.parse_args(argv)
    if args.cmd == "prepare":
        prepare(args.dir, args.host)
        return 0
    if args.cmd == "rights":
        return rights(args.paths)
    return measure(args.dir, args.url)


if __name__ == "__main__":
    sys.exit(main())
