"""Runs INSIDE the twin pod: one-time creation of the twin-owned admin (no live user is ever copied).
Env TWIN_USER / TWIN_PASS. Prints booleans only."""
import json, os, urllib.request, urllib.parse
B = "http://127.0.0.1:8123"; CID = B + "/"


def call(path, body=None, token=None, form=False, method="POST"):
    data = None if body is None else (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    if token: h["Authorization"] = "Bearer " + token
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(B + path, data=data, headers=h, method=method), timeout=30))
    except urllib.error.HTTPError as e:
        return {"_http": e.code}


st = call("/api/onboarding", method="GET")
print("onboarding steps:", [(s["step"], s["done"]) for s in st] if isinstance(st, list) else st)
if isinstance(st, list) and not dict((s["step"], s["done"]) for s in st).get("user"):
    r = call("/api/onboarding/users", {"name": "Twin", "username": os.environ["TWIN_USER"], "password": os.environ["TWIN_PASS"], "client_id": CID, "language": "nl"})
    tok = call("/auth/token", {"grant_type": "authorization_code", "code": r["auth_code"], "client_id": CID}, form=True)["access_token"]
    print("core_config", call("/api/onboarding/core_config", {}, tok))
    print("analytics", call("/api/onboarding/analytics", {}, tok))
    print("integration", call("/api/onboarding/integration", {"client_id": CID, "redirect_uri": CID}, tok).get("_http", "ok"))
else:
    print("user step already done")
