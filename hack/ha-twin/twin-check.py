"""Runs INSIDE the twin pod (kubectl exec -i ... python3 -c "$(cat twin-check.py)"; stdin carries user and password).
T2: /api/config RUNNING with location_name TWIN, T3-lite: counts of unavailable states.
Logs in with the twin-owned admin (two lines on stdin: user, password), a 30 min access token, no LLAT stored.
Prints counts and booleans only."""
import json, os, sys, urllib.request, urllib.parse
B = "http://127.0.0.1:8123"
CID = B + "/"


def post(path, body, headers=None, form=False):
    data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    h.update(headers or {})
    return json.load(urllib.request.urlopen(urllib.request.Request(B + path, data=data, headers=h), timeout=20))


USER = sys.stdin.readline().rstrip("\n"); PW = sys.stdin.readline().rstrip("\n")
flow = post("/auth/login_flow", {"client_id": CID, "handler": ["homeassistant", None], "redirect_uri": CID})
res = post("/auth/login_flow/" + flow["flow_id"], {"username": USER, "password": PW, "client_id": CID})
tok = post("/auth/token", {"grant_type": "authorization_code", "code": res["result"], "client_id": CID}, form=True)["access_token"]
H = {"Authorization": "Bearer " + tok}
cfg = json.load(urllib.request.urlopen(urllib.request.Request(B + "/api/config", headers=H), timeout=20))
st = json.load(urllib.request.urlopen(urllib.request.Request(B + "/api/states", headers=H), timeout=60))
un = sum(1 for s in st if s["state"] in ("unavailable", "unknown"))
print(json.dumps({"state": cfg["state"], "location_name": cfg["location_name"], "version": cfg["version"],
                  "entities": len(st), "unavailable_or_unknown": un}))
sys.exit(0 if cfg["state"] == "RUNNING" and cfg["location_name"] == "TWIN" else 1)
