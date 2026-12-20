#!/usr/bin/env python3
"""PQC rank 4 + 13 (tsk-2026-12-20-113): Cloudflare tokens and the dead tunnel.

Sander makes ONE temporary token (template "Create additional tokens", expires tomorrow) and drops it into
$STATE/cf-master.token with `read -rs` over ssh (see the card). From that one token this script:
  1. makes a 1-hour helper token (Zone Read, Account Settings Read, Cloudflare Tunnel Edit),
  2. makes two zone-scoped tokens (cert-manager, external-dns: Zone Read + DNS Edit on the one zone, 1 year),
  3. proves both against the Cloudflare API,
  4. swaps cert-manager/issuers/secret.sops.yaml and external-dns-cloudflare-internal/app/secret.sops.yaml on
     origin/main (Flux applies; reloader restarts external-dns) and fixes the expiry list,
  5. verifies: the in-cluster secrets, external-dns without auth errors, a DNS-01 probe on the staging issuer,
  6. revokes the old live token (by id, via /user/tokens/verify), and with --revoke-other every other token it can
     see that is not part of tonight (names are printed first),
  7. deletes the old tunnel (rank 13) only when it has no connections and no DNS record points at it,
  8. deletes the helper token and the master token itself.

Default is a DRY RUN: read-only calls with the live tokens (and the master if present), no write anywhere.
`--apply` does the work. Never prints a token value, only ids' hashes, names and counts.
CF_API overrides the API base (tests run against tests/mock_cf.py); --no-cluster skips git/flux/kubectl parts.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import secrets as pysecrets
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pqclib as L  # noqa: E402

API = os.environ.get("CF_API", "https://api.cloudflare.com/client/v4")
MASTER_FILE = os.path.join(L.STATE, "cf-master.token")
RUN = time.strftime("%Y%m%d", time.gmtime())
F_CERT = "kubernetes/main/apps/cert-manager/cert-manager/issuers/secret.sops.yaml"
F_EDNS = "kubernetes/main/apps/network/external-dns-cloudflare-internal/app/secret.sops.yaml"
F_EXPIRY = "kubernetes/main/apps/observability/aiops/app/token-expiry-configmap.yaml"
F_CLUSTER = "kubernetes/main/cluster/cluster-secrets.sops.yaml"


def h(s):
    return hashlib.sha256(str(s).encode()).hexdigest()[:8]


def call(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {}


def ok(code, j):
    return code == 200 and j.get("success", True) is not False


def errs(j):
    return [e.get("code") for e in (j.get("errors") or [])]


class Out:
    """Collects the evidence lines (counts, hashes, names; never values)."""

    def __init__(self):
        self.lines = []

    def __call__(self, msg):
        L.log(msg)
        self.lines.append(msg)


def read_master():
    if not os.path.isfile(MASTER_FILE):
        return None
    if oct(os.stat(MASTER_FILE).st_mode & 0o777) != "0o600":
        raise SystemExit("cf-master.token must be mode 600")
    return open(MASTER_FILE).read().strip()


def pick_groups(groups, wanted):
    """wanted: list of (label, scope-substring, [regex alternatives for the name]). Returns {label: {id,name}}."""
    found = {}
    for label, scope, pats in wanted:
        for g in groups:
            if scope not in " ".join(g.get("scopes") or []):
                continue
            if any(re.fullmatch(p, g["name"]) for p in pats):
                found[label] = {"id": g["id"], "name": g["name"]}
                break
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--no-cluster", action="store_true", help="test mode: no git, flux or kubectl")
    ap.add_argument("--revoke-other", action="store_true", help="also delete every other token the master can see")
    ap.add_argument("--skip-tunnel", action="store_true")
    a = ap.parse_args()
    out = Out()
    mode = "APPLY" if a.apply else "DRY-RUN"
    out("cf-rotate %s start" % mode)
    master = read_master()
    out("master token file: %s" % ("present" if master else "absent"))
    if a.apply and not master:
        raise SystemExit("no master token; nothing done")

    # ---- the live tokens: same value? user-owned? id?
    old = {}
    if not a.no_cluster:
        for ns, name in (("cert-manager", "cert-manager-secret"), ("network", "external-dns-secret")):
            v = L.secret_value(ns, name, "api-token")
            old[name] = v
            out("live secret %s/%s: token#%s" % (ns, name, h(v) if v else "MISSING"))
        vals = {v for v in old.values() if v}
        out("distinct live tokens: %d" % len(vals))
    elif os.environ.get("TEST_OLD_TOKEN"):
        old = {"test": os.environ["TEST_OLD_TOKEN"]}
    old_ids = {}
    for v in {v for v in old.values() if v}:
        c, j = call("GET", "/user/tokens/verify", v)
        r = j.get("result") or {}
        out("old token#%s verify: http %s status=%s expires=%s user-owned=%s" % (h(v), c, r.get("status"),
                                                                              r.get("expires_on"), bool(r.get("id"))))
        if r.get("id"):
            old_ids[v] = r["id"]
        c, j = call("GET", "/zones?per_page=5", v)
        zones = j.get("result") or []
        out("old token#%s zones visible: %d" % (h(v), len(zones)))

    # ---- master
    if master:
        c, j = call("GET", "/user/tokens/verify", master)
        r = j.get("result") or {}
        out("master verify: http %s status=%s" % (c, r.get("status")))
        if not ok(c, j) or r.get("status") != "active":
            raise SystemExit("master token not active; stop")
        c, j = call("GET", "/user/tokens/permission_groups", master)
        groups = j.get("result") or []
        out("master can list permission groups: http %s (%d groups)" % (c, len(groups)))
        picked = pick_groups(groups, [
            ("zone_read", "zone", [r"Zone Read"]),
            ("dns_edit", "zone", [r"DNS Write", r"DNS Edit"]),
            ("acct_read", "account", [r"Account Settings Read"]),
            ("tunnel_edit", "account", [r"Cloudflare Tunnel Write", r"Cloudflare Tunnel Edit"]),
        ])
        out("permission groups resolved: %s of 4 (%s)" % (len(picked), ", ".join(sorted(picked))))
        if len(picked) != 4:
            raise SystemExit("permission groups missing: %s" % (set(["zone_read", "dns_edit", "acct_read",
                                                                      "tunnel_edit"]) - set(picked)))
        c, j = call("GET", "/user/tokens", master)
        toks = j.get("result") or []
        out("tokens visible to master: %d" % len(toks))
        for t in toks:
            out("  token name=%r id#%s status=%s" % (t.get("name"), h(t.get("id")), t.get("status")))

    # ---- cluster-side checks that need no master
    if not a.no_cluster:
        wt_probe = L.REPO
        cs = L.sops_load(os.path.join(wt_probe, F_CLUSTER))["stringData"]
        domain = cs["SECRET_DOMAIN"]
        tunnel_id = cs.get("SECRET_CLOUDFLARE_TUNNEL_ID")
        out("domain read from cluster-secrets (len %d), tunnel id present: %s" % (len(domain), bool(tunnel_id)))
        for f in (F_CERT, F_EDNS):
            d = L.sops_load(os.path.join(wt_probe, f))
            out("sops %s decrypts, stringData keys: %s" % (os.path.basename(os.path.dirname(f)),
                                                           sorted(d["stringData"])))
        out("Kustomizations for cert-manager issuers: %s" % L.ks_for_path("cert-manager/cert-manager/issuers"))
        out("Kustomizations for external-dns-internal: %s" % L.ks_for_path("external-dns-cloudflare-internal"))
        out("Kustomizations not Ready now: %d" % len(L.flux_not_ready()))
    else:
        domain, tunnel_id = "example.test", os.environ.get("TEST_TUNNEL_ID")

    if not a.apply:
        out("DRY-RUN done: nothing was written, nothing revoked")
        print("evidence:", L.evidence("cf-dryrun", out.lines))
        return 0

    # ================= APPLY =================
    new_cert = new_edns = helper = None
    try:
        exp_new = (datetime.datetime.utcnow() + datetime.timedelta(days=364)).strftime("%Y-%m-%dT23:59:59Z")
        exp_helper = (datetime.datetime.utcnow() + datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        acct_res = {"com.cloudflare.api.account.*": "*"}
        # 1. helper token
        body = {"name": "pqc-helper-%s" % RUN, "expires_on": exp_helper, "policies": [
            {"effect": "allow", "resources": {"com.cloudflare.api.account.zone.*": "*"},
             "permission_groups": [{"id": picked["zone_read"]["id"]}]},
            {"effect": "allow", "resources": acct_res,
             "permission_groups": [{"id": picked["acct_read"]["id"]}, {"id": picked["tunnel_edit"]["id"]}]}]}
        c, j = call("POST", "/user/tokens", master, body)
        if not ok(c, j):
            raise SystemExit("helper token create failed: http %s codes %s" % (c, errs(j)))
        helper = {"id": j["result"]["id"], "value": j["result"]["value"]}
        out("helper token created id#%s (expires %s)" % (h(helper["id"]), exp_helper))
        time.sleep(3)
        c, j = call("GET", "/zones?name=" + domain, helper["value"])
        zr = j.get("result") or []
        if not zr:
            raise SystemExit("zone for the domain not found with the helper token: http %s" % c)
        zone = zr[0]["id"]
        out("zone found id#%s" % h(zone))
        c, j = call("GET", "/accounts", helper["value"])
        accts = j.get("result") or []
        out("accounts visible: %d" % len(accts))
        acct = accts[0]["id"] if len(accts) == 1 else None

        # 2. the two scoped tokens
        def mk(name):
            b = {"name": name, "expires_on": exp_new, "policies": [{
                "effect": "allow", "resources": {"com.cloudflare.api.account.zone." + zone: "*"},
                "permission_groups": [{"id": picked["zone_read"]["id"]}, {"id": picked["dns_edit"]["id"]}]}]}
            c, j = call("POST", "/user/tokens", master, b)
            if not ok(c, j):
                raise SystemExit("create %s failed: http %s codes %s" % (name, c, errs(j)))
            return {"id": j["result"]["id"], "value": j["result"]["value"], "name": name}
        new_cert = mk("vdhinfra-cert-manager-dns01-%s" % RUN)
        new_edns = mk("vdhinfra-external-dns-%s" % RUN)
        out("new tokens created: cert-manager id#%s, external-dns id#%s, expire %s" % (
            h(new_cert["id"]), h(new_edns["id"]), exp_new))
        time.sleep(5)
        # 3. prove them
        for t in (new_cert, new_edns):
            c1, j1 = call("GET", "/user/tokens/verify", t["value"])
            c2, j2 = call("GET", "/zones/%s/dns_records?per_page=1" % zone, t["value"])
            c3, j3 = call("GET", "/zones/%s" % zone, t["value"])
            c4, j4 = call("GET", "/user/tokens", t["value"])   # must be refused: scoped tokens cannot mint tokens
            out("prove %s: verify=%s dns-list=%s zone-read=%s mint-refused=%s" % (
                t["name"], (j1.get("result") or {}).get("status"), c2, c3, c4 != 200))
            if (j1.get("result") or {}).get("status") != "active" or c2 != 200 or c3 != 200 or c4 == 200:
                raise SystemExit("new token %s failed its proof; nothing swapped" % t["name"])
        old_probe = [call("GET", "/zones/%s/dns_records?per_page=1" % zone, v)[0] for v in old_ids]
        out("old live token(s) still work (rollback possible): %s" % old_probe)

        # 4/5. swap + verify (cluster)
        if not a.no_cluster:
            swap_and_verify(out, new_cert, new_edns)
        else:
            out("cluster swap and verify SKIPPED (--no-cluster)")

        # 6. revoke the old live token(s)
        for v, tid in old_ids.items():
            if tid in (new_cert["id"], new_edns["id"]):
                continue
            c, j = call("DELETE", "/user/tokens/" + tid, master)
            out("old token#%s revoke: http %s" % (h(v), c))
            time.sleep(3)
            c2, j2 = call("GET", "/user/tokens/verify", v)
            out("old token#%s afterwards: http %s (expect 401/403)" % (h(v), c2))
        if a.revoke_other:
            keep = {new_cert["id"], new_edns["id"], helper["id"]}
            mv, mj = call("GET", "/user/tokens/verify", master)
            keep.add((mj.get("result") or {}).get("id"))
            c, j = call("GET", "/user/tokens", master)
            for t in j.get("result") or []:
                if t["id"] in keep or t["id"] in old_ids.values():
                    continue
                c2, _ = call("DELETE", "/user/tokens/" + t["id"], master)
                out("other token name=%r id#%s revoke: http %s" % (t.get("name"), h(t["id"]), c2))

        # 7. tunnel (rank 13)
        if a.skip_tunnel or not tunnel_id:
            out("tunnel step skipped")
        elif not acct:
            out("tunnel step NOT done: %d accounts visible, need exactly 1" % len(accts))
        else:
            delete_tunnel(out, helper["value"], acct, zone, tunnel_id)
    finally:
        # 8. helper and master go, whatever happened above
        if helper:
            c, _ = call("DELETE", "/user/tokens/" + helper["id"], master)
            out("helper token deleted: http %s" % c)
        if master and a.apply:
            c, j = call("GET", "/user/tokens/verify", master)
            mid = (j.get("result") or {}).get("id")
            if mid and new_cert and new_edns:  # only when the swap got far enough that the master is no longer needed
                c, _ = call("DELETE", "/user/tokens/" + mid, master)
                out("master token deleted: http %s" % c)
                if c == 200:
                    os.remove(MASTER_FILE)
            else:
                out("master token KEPT (the run did not finish); delete it by hand when done")
        print("evidence:", L.evidence("cf-apply", out.lines))
    return 0


def delete_tunnel(out, tok, acct, zone, tunnel_id):
    c, j = call("GET", "/accounts/%s/cfd_tunnel/%s" % (acct, tunnel_id), tok)
    if c == 404 or (c == 200 and (j.get("result") or {}).get("deleted_at")):
        out("old tunnel id#%s: already gone (http %s)" % (h(tunnel_id), c))
        return
    if c != 200:
        out("old tunnel id#%s: lookup http %s codes %s; NOT deleted" % (h(tunnel_id), c, errs(j)))
        return
    r = j["result"]
    conns = r.get("connections") or []
    out("old tunnel id#%s: name=%r status=%s connections=%d" % (h(tunnel_id), r.get("name"), r.get("status"),
                                                                 len(conns)))
    c, j = call("GET", "/zones/%s/dns_records?per_page=5000&content=%s.cfargotunnel.com" % (zone, tunnel_id), tok)
    refs = j.get("result") or []
    out("DNS records pointing at it: %d" % len(refs))
    if conns or refs:
        out("tunnel NOT deleted: it has connections or DNS references (rule: never delete a live tunnel)")
        return
    c, j = call("DELETE", "/accounts/%s/cfd_tunnel/%s" % (acct, tunnel_id), tok)
    out("old tunnel delete: http %s codes %s" % (c, errs(j)))
    c, j = call("GET", "/accounts/%s/cfd_tunnel/%s" % (acct, tunnel_id), tok)
    out("old tunnel afterwards: http %s deleted_at=%s" % (c, bool((j.get("result") or {}).get("deleted_at"))))


def swap_and_verify(out, new_cert, new_edns):
    import yaml  # noqa: F401  (pqclib imports it too)
    wt = L.new_wt("cf-" + RUN)
    cwd = os.getcwd()
    try:
        os.chdir(wt)
        L.sops_set_string(F_CERT, {"api-token": new_cert["value"]})
        L.sops_set_string(F_EDNS, {"api-token": new_edns["value"]})
        txt = open(F_EXPIRY).read()
        new_exp = (datetime.datetime.utcnow() + datetime.timedelta(days=364)).strftime("%Y-%m-%dT23:59:59Z")
        txt2, n = re.subn(r'("name": "cloudflare/[a-z0-9-]+".*?"expires": ")[^"]+(")', r"\g<1>%s\g<2>" % new_exp,
                          txt, flags=re.S)
        open(F_EXPIRY, "w").write(txt2)
        out("expiry list: %d cloudflare entries set to %s" % (n, new_exp))
        sha = L.commit_push(wt, [F_CERT, F_EDNS, F_EXPIRY],
                            "sec(pqc-a): rank 4 rotate Cloudflare tokens (scoped zone tokens, 1 year) (chg-2026-12-03-004)")
        out("pushed %s" % sha)
    finally:
        os.chdir(cwd)
        L.drop_wt(wt)
    ks = L.ks_for_path("cert-manager/cert-manager/issuers") + L.ks_for_path("external-dns-cloudflare-internal")
    bad = L.flux_sync(sorted(set(ks)))
    out("flux reconciled %s; not Ready: %d" % (sorted(set(ks)), len(bad)))
    ok_cert = L.wait_for(lambda: L.secret_value("cert-manager", "cert-manager-secret", "api-token") == new_cert["value"], 180)
    ok_edns = L.wait_for(lambda: L.secret_value("network", "external-dns-secret", "api-token") == new_edns["value"], 180)
    out("in-cluster secrets equal the new tokens: cert-manager=%s external-dns=%s" % (ok_cert, ok_edns))
    if not (ok_cert and ok_edns):
        raise SystemExit("swap not visible in the cluster; old token NOT revoked. Roll back: git revert the sec(pqc-a) rank 4 commit")
    time.sleep(40)  # reloader restarts external-dns
    for dep in ("external-dns-cloudflare-internal", "external-dns-cloudflare-external"):
        p = L.kubectl("-n", "network", "logs", "deploy/" + dep, "--since=3m", check=False)
        bad_lines = [l for l in p.stdout.splitlines() if re.search(r"(?i)\b(403|401|unauthori[sz]ed|authentication|invalid (api )?token)\b", l)]
        out("%s: log lines since restart %d, auth errors %d" % (dep, len(p.stdout.splitlines()), len(bad_lines)))
        if bad_lines:
            raise SystemExit("auth errors in %s after the swap; old token NOT revoked" % dep)
    # DNS-01 probe on the staging issuer
    name = "pqc-cf-probe-" + pysecrets.token_hex(3)
    cert = {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
            "metadata": {"name": name, "namespace": "cert-manager"},
            "spec": {"secretName": name, "issuerRef": {"name": "letsencrypt-staging", "kind": "ClusterIssuer"},
                     "dnsNames": ["%s.%s" % (name, L.sops_load(os.path.join(L.REPO, F_CLUSTER))["stringData"]["SECRET_DOMAIN"])]}}
    L.kubectl("apply", "-f", "-", inp=json.dumps(cert))
    ready = L.wait_for(lambda: L.kubectl("-n", "cert-manager", "get", "certificate", name, "-o",
                                         "jsonpath={.status.conditions[?(@.type=='Ready')].status}",
                                         check=False).stdout == "True", 240, every=15)
    out("cert-manager DNS-01 probe (staging) Ready=%s" % ready)
    L.kubectl("-n", "cert-manager", "delete", "certificate", name, "--ignore-not-found", check=False)
    L.kubectl("-n", "cert-manager", "delete", "secret", name, "--ignore-not-found", check=False)
    if not ready:
        raise SystemExit("DNS-01 probe failed; old token NOT revoked (still valid, rollback = git revert)")


if __name__ == "__main__":
    sys.exit(main())
