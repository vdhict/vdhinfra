#!/usr/bin/env python3
"""PQC rank 3 (tsk-2026-12-20-113), team side: swap the ESO/Connect secret to the NEW Connect server and verify.

Precondition: Sander ran connect-new.sh (new server, tokens written into the 1Password items, credentials and the
home-infra token shipped to $STATE/connect-new/ on the Mini).

  connect-swap.py             dry run: checks the shipped files, the old state, the 10 stores; writes nothing
  connect-swap.py --apply     swap external-secrets/app/secret.sops.yaml on origin/main (commit + push), Flux, wait for
                              the new Connect pod, force-refresh the 10 token ExternalSecrets, prove every token
                              against the new server (vault names), 10 of 10 stores Ready, no new ExternalSecret errors.
                              On any failure: automatic `git revert` of the swap commit and the same checks.
  connect-swap.py --rollback  the same revert by hand (uses $STATE/connect-swap.sha)

Rollback limit (say it out loud): git revert brings the OLD credentials and old home-infra token back, but the 1Password
items already hold the NEW tokens. Old tokens are in the item history (1Password: item, History, Restore). The old
Connect server is only deleted after this passes (connect-new.sh --retire-old), so the old tokens stay valid until then.
Never prints a value: hashes, counts, vault names, HTTP codes.
"""
import argparse
import base64
import hashlib
import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pqclib as L  # noqa: E402

F_ESO = "kubernetes/main/apps/security/external-secrets/app/secret.sops.yaml"
NEW = os.path.join(L.STATE, "connect-new")
SHA_FILE = os.path.join(L.STATE, "connect-swap.sha")
# (namespace, secret, key, ExternalSecret name, expected vault) : the 10 store tokens
TOKENS = [
    ("security", "onepassword-connect-secret", "token", None, "home-infra"),
    ("security", "onepassword-devtenant-build-token", "token", "onepassword-devtenant-build-token", "passkey-point-devtenant-build"),
    ("security", "onepassword-devtenant-ops-token", "token", "onepassword-devtenant-ops-token", "passkey-point-devtenant-ops"),
    ("security", "onepassword-mypka-token", "token", "onepassword-mypka-token", "mypka-cluster"),
    ("devtenant-build", "devtenant-dev-write-tokens", "dev", "devtenant-dev-write-tokens", "passkey-point-dev"),
    ("devtenant-build", "devtenant-dev-write-tokens", "dev-app", "devtenant-dev-write-tokens", "passkey-point-dev-app"),
    ("devtenant-build", "devtenant-ops-write-token", "token", "devtenant-ops-write-token", "passkey-point-devtenant-ops"),
    ("lab-passkey", "onepassword-connect-lab-passkey", "token", "onepassword-connect-lab-passkey", "passkey-point-lab"),
    ("lab-passkey", "onepassword-connect-lab-passkey-devapp", "token", "onepassword-connect-lab-passkey-devapp", "passkey-point-dev-app"),
    ("passkey-point-e2e", "onepassword-passkey-point-dev-token", "token", "onepassword-passkey-point-dev-token", "passkey-point-dev"),
]
# ExternalSecrets that fill token Secrets but are not in TOKENS' list above (same item, other namespace)
EXTRA_ES = [("lab-passkey-dotnet", "onepassword-connect-lab-passkey-dotnet-devapp"),
            ("lab-passkey-dotnet-maxsession", "onepassword-connect-lab-passkey-dotnet-maxsession-devapp")]


def h(s):
    return hashlib.sha256(str(s).encode()).hexdigest()[:8]


def stores():
    items = json.loads(L.kubectl("get", "clustersecretstore,secretstore", "-A", "-o", "json").stdout)["items"]
    bad = [i["metadata"]["name"] for i in items
           if not any(c["type"] == "Ready" and c["status"] == "True" for c in i["status"].get("conditions", []))]
    return len(items), bad


def es_intervals(pairs):
    """{(ns, es): refreshInterval string} for the given ExternalSecrets."""
    out = {}
    for ns, es in pairs:
        p = L.kubectl("-n", ns, "get", "externalsecret", es, "-o", "jsonpath={.spec.refreshInterval}", check=False)
        out[(ns, es)] = p.stdout.strip() if p.returncode == 0 else None
    return out


def patch_interval(ns, es, value):
    L.kubectl("-n", ns, "patch", "externalsecret", es, "--type", "merge",
              "-p", json.dumps({"spec": {"refreshInterval": value}}), check=False)


def es_not_ready():
    items = json.loads(L.kubectl("get", "externalsecret", "-A", "-o", "json").stdout)["items"]
    return sorted(i["metadata"]["namespace"] + "/" + i["metadata"]["name"] for i in items
                  if not any(c["type"] == "Ready" and c["status"] == "True" for c in i["status"].get("conditions", [])))


class Connect:
    def __init__(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.p = subprocess.Popen(["kubectl", "-n", "security", "port-forward", "svc/onepassword-connect",
                                   "%d:443" % self.port], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.5).close(); break
            except OSError:
                time.sleep(0.5)
        self.ctx = ssl.create_default_context(); self.ctx.check_hostname = False; self.ctx.verify_mode = ssl.CERT_NONE

    def vaults(self, token):
        r = urllib.request.Request("https://127.0.0.1:%d/v1/vaults" % self.port, headers={"Authorization": "Bearer " + token})
        try:
            x = urllib.request.urlopen(r, timeout=15, context=self.ctx)
            return x.status, sorted(v["name"] for v in json.load(x))
        except urllib.error.HTTPError as e:
            return e.code, []
        except Exception:
            return 0, []

    def close(self):
        self.p.terminate()


def verify(expect_new_hashes):
    """Prove every store token against the live Connect; returns the list of failures."""
    fails = []
    c = Connect()
    try:
        for ns, sec, key, es, vault in TOKENS:
            tok = L.secret_value(ns, sec, key)
            code, names = c.vaults(tok) if tok else (0, [])
            same = (L.secret_hash(ns, sec, key) in expect_new_hashes) if expect_new_hashes else None
            L.log("%s/%s[%s]: token#%s http %s vaults %s (expected %s) changed=%s" % (ns, sec, key, h(tok), code, names, vault, same))
            if code != 200 or names != [vault]:
                fails.append("%s/%s[%s]" % (ns, sec, key))
    finally:
        c.close()
    n, bad = stores()
    L.log("stores: %d, not Ready: %s" % (n, bad))
    if n != 10 or bad:
        fails.append("stores %d/10 Ready" % (n - len(bad)))
    return fails


def revert(wt_name="connect-revert"):
    sha = open(SHA_FILE).read().strip()
    wt = L.new_wt(wt_name)
    try:
        L.sh(["git", "revert", "--no-edit", sha], cwd=wt)
        L.sh(["git", "commit", "--amend", "-q", "-m",
              "revert(pqc-a): rank 3 Connect swap back to the old server (chg-2026-12-03-004)"], cwd=wt)
        out = L.sh(["git", "rev-parse", "--short", "HEAD"], cwd=wt).stdout.strip()
        L.sh(["git", "fetch", "-q", "origin"], cwd=wt)
        L.sh(["git", "rebase", "origin/main"], cwd=wt)
        ok, why = L.gh_push(wt, "origin", "HEAD:main")
        if not ok:
            raise RuntimeError("revert push failed: " + why)
        L.log("reverted: %s" % out)
    finally:
        L.drop_wt(wt)
    ks = [k for k in L.ks_for_path("apps/security/external-secrets") + L.ks_for_path("apps/security/onepassword-connect")]
    L.log("flux not Ready after revert sync: %d" % len(L.flux_sync(sorted(set(ks)))))
    L.log("Connect is back on the OLD credentials. Item values still hold the NEW tokens: restore them from "
          "1Password item history if the stores stay NotReady.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    if a.rollback:
        revert("connect-rollback"); return 0

    cred_b64 = open(os.path.join(NEW, "credentials.b64")).read().strip()
    tok_home = open(os.path.join(NEW, "token.home-infra")).read().strip()
    cj = json.loads(base64.b64decode(cred_b64))
    L.log("new credentials: keys %s, device#%s; home-infra token JWT parts %d, len %d" % (
        sorted(cj), h(cj.get("deviceUuid")), tok_home.count(".") + 1, len(tok_home)))
    old = L.sops_load(os.path.join(L.REPO, F_ESO))["stringData"]
    ocj = json.loads(base64.b64decode(old["1password-credentials.json"]))
    L.log("old credentials: keys %s, device#%s; SOPS stringData keys %s" % (sorted(ocj), h(ocj.get("deviceUuid")), sorted(old)))
    if cj.get("deviceUuid") == ocj.get("deviceUuid"):
        raise SystemExit("the shipped credentials are the OLD server's; stop")
    n, bad = stores()
    base_es_bad = es_not_ready()
    L.log("baseline: stores %d not Ready %s; ExternalSecrets not Ready %d" % (n, bad, len(base_es_bad)))
    base_hash = {(ns, s, k): L.secret_hash(ns, s, k) for ns, s, k, _, _ in TOKENS}
    L.log("baseline token hashes read for %d token secrets" % len(base_hash))
    if not a.apply:
        L.log("DRY-RUN: nothing written")
        return 0
    if n != 10 or bad:
        raise SystemExit("baseline not clean (10 stores Ready needed); stop")

    wt = L.new_wt("connect-swap"); cwd = os.getcwd()
    try:
        os.chdir(wt)
        L.sops_set_string(F_ESO, {"1password-credentials.json": cred_b64, "token": tok_home})
        sha = L.commit_push(wt, [F_ESO], "sec(pqc-a): rank 3 swap 1Password Connect to a new server (chg-2026-12-03-004)")
    finally:
        os.chdir(cwd); L.drop_wt(wt)
    open(SHA_FILE, "w").write(sha + "\n")
    L.log("pushed %s" % sha)
    try:
        ks = sorted(set(L.ks_for_path("apps/security/external-secrets") + L.ks_for_path("apps/security/onepassword-connect")))
        L.log("flux not Ready after sync: %d (%s)" % (len(L.flux_sync(ks)), ks))
        okc = L.wait_for(lambda: L.secret_value("security", "onepassword-connect-secret", "token") == tok_home, 240)
        L.log("cluster Secret onepassword-connect-secret holds the new token: %s" % okc)
        L.kubectl("-n", "security", "rollout", "status", "deploy/onepassword-connect-web", "--timeout=300s")
        time.sleep(20)
        # the home-infra store now works on the new server; refresh every token ExternalSecret
        # An ExternalSecret with refreshInterval 0 never re-reads the item, not even on a force-sync annotation
        # (measured 2026-12-20: devtenant-build/devtenant-dev-write-tokens). Give those a 1m interval for this
        # run; the finally below puts the original back, and Flux owns the spec anyway.
        stamp = str(int(time.time()))
        pairs = sorted({(t[0], t[3]) for t in TOKENS if t[3]} | set(EXTRA_ES))
        orig = es_intervals(pairs)
        zero = [k for k, v in orig.items() if v in ("0", "0s", "0m", "0h")]
        L.log("ExternalSecrets with refreshInterval 0, given 1m for this run: %s" % ["%s/%s" % k for k in zero])
        for ns, es in zero:
            patch_interval(ns, es, "1m")
        for ns, es in pairs:
            L.kubectl("-n", ns, "annotate", "externalsecret", es, "force-sync=" + stamp, "--overwrite", check=False)
        def tokens_moved():
            return all(L.secret_hash(ns, s, k) != base_hash[(ns, s, k)] for ns, s, k, es, _ in TOKENS if es)
        moved = L.wait_for(tokens_moved, 300, every=10)
        L.log("all 9 ES-filled token Secrets changed to the new values: %s" % moved)
        for ns, es in zero:
            patch_interval(ns, es, orig[(ns, es)])
        # stores for the dependent vaults pick the new tokens up on their next reconcile; give them time
        L.wait_for(lambda: stores()[1] == [], 240, every=10)
        fails = verify(None)
        # an ExternalSecret that is not Ready only counts when it is new against the baseline AND still not Ready
        # after a retry window (a transient one, like devtenant-tapsim-key resyncing behind its store, clears itself)
        L.wait_for(lambda: not [e for e in es_not_ready() if e not in base_es_bad], 180, every=15)
        new_es_bad = [e for e in es_not_ready() if e not in base_es_bad]
        L.log("new ExternalSecret errors vs baseline: %d %s" % (len(new_es_bad), new_es_bad[:5]))
        chk = os.path.join(L.REPO, "hack/ops/pqc-connect-check.sh")
        if os.path.exists(chk):
            rc = subprocess.run([chk, "verify"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
            L.log("pqc-connect-check.sh verify rc=%d" % rc)
        if not moved or fails or new_es_bad:
            raise RuntimeError("verification failed: moved=%s fails=%s new_es_bad=%d" % (moved, fails, len(new_es_bad)))
    except BaseException as e:
        L.log("FAIL (%s): rolling back the git change automatically" % str(e)[:160])
        revert()
        return 1
    L.log("PASS: 10 of 10 stores Ready on the new Connect server. Next: connect-new.sh --retire-old <old server name>")
    L.evidence("connect-swap", ["PASS", "sha " + sha, "stores 10/10"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
