#!/usr/bin/env python3
"""chg-2026-11-28-112 behavioural isolation check for ONE test account (Argus C1, C3, design ev 61 §7.2).

stdin: the account's Open WebUI session token (never printed). argv: v|k <surface> where surface is 253 (envoy-gezin,
the tailnet surface) or 241 (envoy-internal, LAN). Talks to https://chat.bluejungle.net pinned to that IP (SNI/Host
stay the real name). Prints status codes, booleans and counts only; never a name, email or chat text.
Exit 0 only if every assertion holds. Sends NO chat to the account's own model (that is the test run, not the check).
"""
import json
import socket
import ssl
import sys
import urllib.error
import urllib.request

KEY, SURF = sys.argv[1], sys.argv[2]
OWN = {"v": "hermes-agent-profiel-test", "k": "hermes-agent-profiel-test-kind"}[KEY]
OWN_GROUP = {"v": "owui-profiel-test", "k": "owui-profiel-test-kind"}[KEY]
IP = {"253": "172.16.2.253", "241": "172.16.2.241"}[SURF]
HOST = "chat.bluejungle.net"
TOK = sys.stdin.read().strip()
assert TOK.count(".") == 2, "no session token on stdin"

_orig = socket.getaddrinfo
socket.getaddrinfo = lambda h, *a, **k: _orig(IP if h == HOST else h, *a, **k)   # --resolve, SNI unchanged


def call(method, path, body=None):
    r = urllib.request.Request("https://" + HOST + path, method=method,
                               data=json.dumps(body).encode() if body is not None else None,
                               headers={"Authorization": "Bearer " + TOK, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=60, context=ssl.create_default_context()) as x:
            raw = x.read()
            try:
                return x.status, json.loads(raw or b"null")
            except ValueError:
                return x.status, None
    except urllib.error.HTTPError as e:
        return e.code, None


err = []


def check(name, ok, detail=""):
    print(f"  {name}: {'PASS' if ok else 'FAIL'} {detail}".rstrip())
    if not ok:
        err.append(name)


print(f"teamtest-{KEY} via .{SURF}")
st, me = call("GET", "/api/v1/auths/")
check("session valid, role user (C1)", st == 200 and (me or {}).get("role") == "user", f"status={st}")
st, gr = call("GET", "/api/v1/users/groups")
names = [g.get("name") for g in (gr or [])] if isinstance(gr, list) else []
check("groups == [own test group] (C1)", names == [OWN_GROUP], f"count={len(names)}")
st, ms = call("GET", "/api/models")
ids = sorted(m.get("id") for m in ((ms or {}).get("data") or [])) if isinstance(ms, dict) else []
check("model list == [own model]", ids == [OWN], f"count={len(ids)}")
for path in ("/api/v1/users/search", "/api/v1/users/search?query=a", "/api/v1/users/00000000-0000-0000-0000-000000000000/info"):
    st, _ = call("GET", path)
    check(f"user directory closed {path.split('?')[0]} (C3)", st == 403, f"status={st}")
st, _ = call("GET", "/api/v1/users/all")
check("users/all closed (C3)", st in (401, 403), f"status={st}")
st, ch = call("GET", "/api/v1/channels/")
check("no channels (C3)", st in (401, 403, 404) or ch == [], f"status={st}")
for path in ("/api/v1/knowledge/", "/api/v1/prompts/", "/api/v1/tools/", "/api/v1/notes/"):
    st, body = call("GET", path)
    n = len(body) if isinstance(body, list) else len((body or {}).get("items") or []) if isinstance(body, dict) else 0
    check(f"nothing shared {path} (C3)", st in (401, 403, 404) or n == 0, f"status={st} items={n}")
st, cfg = call("GET", "/api/config")
feat = (cfg or {}).get("features") or {}
check("direct connections off (C3)", not feat.get("enable_direct_connections"), "")
for fam in ("hermes-agent-profiel-1", "hermes-agent-profiel-2", "hermes-agent-profiel-3", "hermes-agent-profiel-4", "gezin"):
    st, _ = call("POST", "/api/chat/completions", {"model": fam, "stream": False,
                                                    "messages": [{"role": "user", "content": "isolation check"}]})
    check(f"family model refused: {fam}", st in (400, 401, 403, 404), f"status={st}")
print("EXIT", 1 if err else 0, err if err else "")
sys.exit(1 if err else 0)
