"""Runs INSIDE the twin pod (stdin: user, password, then one entity id per line). Removes leftover registry entries of
entities that no longer exist (state unavailable AND restored); a line "state:<entity>" instead deletes a leftover mock state, e.g. the V7 test automation after the twin went back to
its original automations.yaml. Refuses an entity that is not unavailable. Prints names only."""
import asyncio, json, sys, urllib.request, urllib.parse

B = "http://127.0.0.1:8123"; CID = B + "/"


def post(path, body, form=False):
    data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
    h = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    return json.load(urllib.request.urlopen(urllib.request.Request(B + path, data=data, headers=h), timeout=20))


async def main():
    import aiohttp
    user = sys.stdin.readline().rstrip("\n"); pw = sys.stdin.readline().rstrip("\n")
    ents = [l.strip() for l in sys.stdin if l.strip()]
    flow = post("/auth/login_flow", {"client_id": CID, "handler": ["homeassistant", None], "redirect_uri": CID})
    res = post("/auth/login_flow/" + flow["flow_id"], {"username": user, "password": pw, "client_id": CID})
    tok = post("/auth/token", {"grant_type": "authorization_code", "code": res["result"], "client_id": CID}, form=True)["access_token"]
    H = {"Authorization": "Bearer " + tok}
    st = {s["entity_id"]: s["state"] for s in json.load(urllib.request.urlopen(urllib.request.Request(B + "/api/states", headers=H), timeout=60))}
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect("ws://127.0.0.1:8123/api/websocket") as ws:
            await ws.receive_json(); await ws.send_json({"type": "auth", "access_token": tok}); await ws.receive_json()
            for i, e in enumerate(ents, 1):
                if e.startswith("state:"):
                    try:
                        urllib.request.urlopen(urllib.request.Request(B + "/api/states/" + e[6:], headers=H, method="DELETE"), timeout=20).read()
                        print("state deleted", e[6:])
                    except Exception:
                        print("no state", e[6:])
                    continue
                if st.get(e, "unavailable") != "unavailable":
                    print("refused (still available):", e); continue
                await ws.send_json({"id": i, "type": "config/entity_registry/remove", "entity_id": e})
                r = await ws.receive_json()
                print("removed" if r.get("success") else "not removed (%s)" % (r.get("error") or {}).get("code"), e)


asyncio.run(main())
