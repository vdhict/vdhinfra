#!/usr/bin/env python3
"""chg-2026-11-04-004: create the 1Password item `forgejo-oidc` (vault home-infra) with field OIDC_CLIENT_SECRET.

The value is generated here (48 alphanumeric, inside the 32..72 bcrypt guard of the ESO template), sent once to
1Password Connect through a short-lived port-forward, and never printed or written to disk. If the item already exists
nothing is changed. ESO renders it twice: the plaintext for Forgejo (devtools/forgejo-oauth-authelia) and a bcrypt
digest for Authelia (security/authelia-oidc-forgejo).

wq-284 plan B (chg-2026-12-03-004): Connect is HTTPS-only (Service 443 -> pod 8443). The port-forward goes to 443;
TLS trusts ONLY the cluster's Connect CA (pinned public cert, ConfigMap security/onepassword-connect-ca-public; the
CA Secret is never read; held in memory, not written) and checks the certificate against the Connect name (SNI + hostname check). No verify skip.
"""
import base64
import http.client
import json
import secrets
import socket
import ssl
import string
import subprocess
import time
import urllib.parse
import urllib.request

PORT = 18082
TITLE = "forgejo-oidc"
NAME = "onepassword-connect.security.svc.cluster.local"


class _PortForward(http.client.HTTPSConnection):
    """TCP to the local port-forward; TLS SNI and hostname check on the Connect name."""

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", PORT), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=NAME)


class _Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PortForward, req, context=self._context)


def _opener():
    pem = subprocess.run(
        ["kubectl", "-n", "security", "get", "configmap", "onepassword-connect-ca-public", "-o", "jsonpath={.data.ca\\.crt}"],
        capture_output=True, check=True).stdout.decode()
    if pem.count("BEGIN CERTIFICATE") != 1:
        raise SystemExit("Connect CA: expected exactly one certificate")
    ctx = ssl.create_default_context(cadata=pem)  # only this CA; system roots are not loaded
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _Handler(context=ctx))


def main():
    tok = base64.b64decode(subprocess.run(
        ["kubectl", "-n", "security", "get", "secret", "onepassword-connect-secret", "-o", "jsonpath={.data.token}"],
        capture_output=True, check=True).stdout).decode()
    opener = _opener()
    pf = subprocess.Popen(["kubectl", "-n", "security", "port-forward", "--address", "127.0.0.1",
                           "svc/onepassword-connect", "%d:443" % PORT],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = "https://%s:%d/v1" % (NAME, PORT)
        hdr = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}

        def call(path, body=None, method="GET"):
            req = urllib.request.Request(base + path, headers=hdr, method=method,
                                         data=json.dumps(body).encode() if body is not None else None)
            with opener.open(req, timeout=15) as r:
                return r.status, json.load(r)

        for _ in range(15):
            try:
                opener.open("https://%s:%d/health" % (NAME, PORT), timeout=2)
                break
            except Exception:
                time.sleep(1)
        vault = [v for v in call("/vaults")[1] if v["name"] == "home-infra"][0]["id"]
        found = call("/vaults/%s/items?filter=%s" % (vault, urllib.parse.quote('title eq "%s"' % TITLE)))[1]
        if found:
            print("item %s exists (id %s); nothing changed" % (TITLE, found[0]["id"]))
            return
        value = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(48))
        status, item = call("/vaults/%s/items" % vault, {
            "vault": {"id": vault}, "title": TITLE, "category": "API_CREDENTIAL",
            "tags": ["chg-2026-11-04-004"],
            "fields": [{"id": "OIDC_CLIENT_SECRET", "label": "OIDC_CLIENT_SECRET", "type": "CONCEALED", "value": value}],
        }, "POST")
        value = None
        print("create item %s: HTTP %d id %s" % (TITLE, status, item.get("id")))
        f = [x for x in call("/vaults/%s/items/%s" % (vault, item["id"]))[1]["fields"] if x.get("label") == "OIDC_CLIENT_SECRET"]
        v = f[0].get("value", "") if f else ""
        print("readback: field present %s, length %d, alnum %s" % (bool(f), len(v), v.isalnum()))
    finally:
        pf.terminate()


if __name__ == "__main__":
    main()
