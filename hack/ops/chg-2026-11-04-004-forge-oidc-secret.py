#!/usr/bin/env python3
"""chg-2026-11-04-004: create the 1Password item `forgejo-oidc` (vault home-infra) with field OIDC_CLIENT_SECRET.

The value is generated here (48 alphanumeric, inside the 32..72 bcrypt guard of the ESO template), sent once to
1Password Connect through a short-lived port-forward, and never printed or written to disk. If the item already exists
nothing is changed. ESO renders it twice: the plaintext for Forgejo (devtools/forgejo-oauth-authelia) and a bcrypt
digest for Authelia (security/authelia-oidc-forgejo).
"""
import base64
import json
import secrets
import string
import subprocess
import time
import urllib.parse
import urllib.request

PORT = 18082
TITLE = "forgejo-oidc"


def main():
    tok = base64.b64decode(subprocess.run(
        ["kubectl", "-n", "security", "get", "secret", "onepassword-connect-secret", "-o", "jsonpath={.data.token}"],
        capture_output=True, check=True).stdout).decode()
    pf = subprocess.Popen(["kubectl", "-n", "security", "port-forward", "svc/onepassword-connect", "%d:80" % PORT],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = "http://127.0.0.1:%d/v1" % PORT
        hdr = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}

        def call(path, body=None, method="GET"):
            req = urllib.request.Request(base + path, headers=hdr, method=method,
                                         data=json.dumps(body).encode() if body is not None else None)
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.load(r)

        for _ in range(15):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT, timeout=2)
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
