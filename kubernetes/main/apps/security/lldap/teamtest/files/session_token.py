"""chg-2026-11-28-112 session-token Job (Argus C7, option O4): one real OIDC login per test account, in-cluster.

For each of teamtest-v / teamtest-k: Open WebUI /oauth/oidc/login -> Authelia first factor (lldap password from this
pod's env, never printed) -> consent -> callback -> Open WebUI `token` cookie (a session JWT). The JWT is written ONLY
into family-ai Secret teamtest-session-<v|k> (key token, plus minted_at / exp_utc), through the Kubernetes API with
this pod's ServiceAccount (RBAC: get+patch on exactly those two names). Nothing secret is printed: output is status
codes, booleans, role, group count and the token's remaining lifetime in hours.

The path is the FAMILY-OUTSIDE surface: chat and auth resolve to envoy-gezin (172.16.2.253, hostAliases), the same
listener a tailnet device uses (local signin 403 there, OIDC only).
Never retries a login (Authelia regulation bans after failed attempts): one attempt per account per run, exit 1 on
any failure. Run: kubectl -n security create job --from=cronjob/teamtest-session teamtest-session-<stamp>.
python3 -I -B, standard library only.
"""
import base64
import http.cookiejar
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CHAT = "https://chat.bluejungle.net"
AUTH = "https://auth.bluejungle.net"
CLIENT_ID = "open-webui"
ACCOUNTS = (("v", "TEAMTEST_V_USER", "TEAMTEST_V_PASS", "owui-profiel-test"),
            ("k", "TEAMTEST_K_USER", "TEAMTEST_K_PASS", "owui-profiel-test-kind"))
NS = "family-ai"
K8S = "https://kubernetes.default.svc"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def opener(jar):
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect(),
                                       urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def call(op, method, url, body=None, headers=None):
    h = {"Accept": "application/json"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        r = op.open(req, timeout=30)
        return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def follow(op, url, stop_host=None, limit=10):
    """GET with manual redirects; stop at the first URL on stop_host that is not a redirect target we must call."""
    for _ in range(limit):
        st, hd, body = call(op, "GET", url)
        loc = hd.get("Location") if hd else None
        if st in (301, 302, 303, 307, 308) and loc:
            url = urllib.parse.urljoin(url, loc)
            if stop_host and urllib.parse.urlparse(url).netloc == stop_host and "/api/" not in urllib.parse.urlparse(url).path:
                return url
            continue
        return url if st < 400 else None
    return None


def jwt_exp_hours(tok):
    try:
        p = tok.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        return None if "exp" not in claims else round((claims["exp"] - time.time()) / 3600, 1), claims.get("exp")
    except Exception:
        return None, None


def login(user, password):
    jar = http.cookiejar.CookieJar()
    op = opener(jar)
    # 1. Open WebUI starts the OIDC flow (state/nonce/PKCE in its own cookies) -> Authelia authorization -> portal
    portal = follow(op, CHAT + "/oauth/oidc/login", stop_host=urllib.parse.urlparse(AUTH).netloc)
    if not portal:
        raise SystemExit("no Authelia portal redirect")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(portal).query)
    flow_id = (q.get("flow_id") or [None])[0]
    print("  portal reached:", True, "flow_id present:", bool(flow_id))
    if not flow_id:
        raise SystemExit("no flow_id")
    # 2. first factor (one attempt only)
    st, _, body = call(op, "POST", AUTH + "/api/firstfactor",
                       {"username": user, "password": password, "keepMeLoggedIn": False,
                        "flow": "openid_connect", "flowID": flow_id})
    print("  firstfactor:", st)
    if st != 200:
        raise SystemExit("first factor refused (no retry)")
    # 3. consent (pre-configured consent may already cover it)
    st, _, body = call(op, "GET", AUTH + "/api/oidc/consent?flow_id=" + urllib.parse.quote(flow_id))
    print("  consent info:", st)
    redirect = None
    if st == 200:
        st, _, body = call(op, "POST", AUTH + "/api/oidc/consent",
                           {"flow_id": flow_id, "client_id": CLIENT_ID, "consent": True, "pre_configured": True})
        print("  consent accept:", st)
        try:
            redirect = json.loads(body)["data"]["redirect_uri"]
        except Exception:
            redirect = None
    if not redirect:
        redirect = AUTH + "/api/oidc/authorization?" + urllib.parse.urlencode({"flow_id": flow_id})
    # 4. authorization -> Open WebUI callback -> session cookie
    follow(op, redirect)
    tok = next((c.value for c in jar if c.name == "token" and c.domain.lstrip(".") == urllib.parse.urlparse(CHAT).netloc), None)
    print("  session cookie:", bool(tok))
    if not tok:
        raise SystemExit("no Open WebUI session")
    st, _, body = call(op, "GET", CHAT + "/api/v1/auths/", headers={"Authorization": "Bearer " + tok})
    me = json.loads(body) if st == 200 else {}
    st2, _, body2 = call(op, "GET", CHAT + "/api/v1/users/groups", headers={"Authorization": "Bearer " + tok})
    groups = [g.get("name") for g in (json.loads(body2) if st2 == 200 else [])]
    return tok, me.get("role"), groups


def store(key, tok, exp):
    sa_tok = open(SA + "/token").read().strip()
    ctx = ssl.create_default_context(cafile=SA + "/ca.crt")
    patch = {"stringData": {"token": tok, "minted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "exp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp)) if exp else ""}}
    req = urllib.request.Request(f"{K8S}/api/v1/namespaces/{NS}/secrets/teamtest-session-{key}", method="PATCH",
                                 data=json.dumps(patch).encode(),
                                 headers={"Authorization": "Bearer " + sa_tok,
                                          "Content-Type": "application/merge-patch+json"})
    with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
        return r.status


fail = 0
for key, uenv, penv, want_group in ACCOUNTS:
    print(f"teamtest-{key}:")
    try:
        tok, role, groups = login(os.environ[uenv], os.environ[penv])
        hours, exp = jwt_exp_hours(tok)
        ok = role == "user" and groups == [want_group]
        print("  role user:", role == "user", "groups == [own test group]:", groups == [want_group],
              "group count:", len(groups), "token hours left:", hours)
        if not ok:
            raise SystemExit("account shape wrong: token NOT stored (C1)")
        print("  stored:", store(key, tok, exp))
    except SystemExit as e:
        print("  FAIL:", e)
        fail = 1
print("EXIT", fail)
sys.exit(fail)
