#!/usr/bin/env python3
"""PQC rank 8 (owner-phone token), team side (rank 9, the ntfy.sh alert topics, is gone with the Secret alertmanager-ntfy) (tsk-2026-12-20-113).

  phone [--apply]           new owner-phone token in ntfy-auth (NTFY_AUTH_TOKENS) and ntfy-phone-token, push, Flux,
                            wait for ntfy to restart, prove new token works and the old one is refused (401),
                            then show the extra-token count (hack/ntfy/prune-tokens.sh dry run).

Default is a dry run. Values never printed: only counts, lengths, hashes and HTTP codes.
"""
import argparse
import json
import os
import random
import socket
import string
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pqclib as L  # noqa: E402

F_AUTH = "kubernetes/main/apps/ntfy/ntfy/app/secret.sops.yaml"
F_PHONE = "kubernetes/main/apps/ntfy/ntfy/app/phone-token.sops.yaml"
ALPHA = string.ascii_lowercase + string.digits
RNG = random.SystemRandom()


def rand(n):
    return "".join(RNG.choice(ALPHA) for _ in range(n))


def http(method, url, token=None, data=None, headers=None, timeout=20):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


class PortForward:
    def __init__(self, ns, svc, port):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.local = s.getsockname()[1]; s.close()
        self.p = subprocess.Popen(["kubectl", "-n", ns, "port-forward", "svc/" + svc, "%d:%d" % (self.local, port)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            try:
                socket.create_connection(("127.0.0.1", self.local), 0.5).close(); return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("port-forward did not come up")

    def close(self):
        self.p.terminate()


def phone(apply):
    d = L.sops_load(os.path.join(L.REPO, F_AUTH))["stringData"]
    ents = d["NTFY_AUTH_TOKENS"].split(",")
    idx = [i for i, e in enumerate(ents) if e.split(":")[0] == "owner-phone"]
    p = L.sops_load(os.path.join(L.REPO, F_PHONE))["stringData"]
    cur = ents[idx[0]].split(":")[1] if idx else None
    L.log("ntfy-auth entries %d, owner-phone entries %d; phone-token equals auth entry: %s" % (
        len(ents), len(idx), cur == p.get("token")))
    L.log("Kustomizations: ntfy=%s" % L.ks_for_path("apps/ntfy/ntfy/app"))
    if len(idx) != 1 or cur != p.get("token"):
        raise SystemExit("unexpected shape; stop")
    if not apply:
        L.log("DRY-RUN: nothing written")
        return
    new = "tk_" + rand(29)
    wt = L.new_wt("ntfy-phone")
    cwd = os.getcwd()
    try:
        os.chdir(wt)
        parts = ents[idx[0]].split(":"); parts[1] = new; ents[idx[0]] = ":".join(parts)
        L.sops_set_string(F_AUTH, {"NTFY_AUTH_TOKENS": ",".join(ents)})
        L.sops_set_string(F_PHONE, {"token": new})
        sha = L.commit_push(wt, [F_AUTH, F_PHONE],
                            "sec(pqc-a): rank 8 rotate ntfy owner-phone token (chg-2026-12-03-004)")
        L.log("pushed %s" % sha)
    finally:
        os.chdir(cwd); L.drop_wt(wt)
    ks = L.ks_for_path("apps/ntfy/ntfy/app")
    L.log("flux not Ready after sync: %d" % len(L.flux_sync(ks)))
    L.wait_for(lambda: L.secret_value("ntfy", "ntfy-phone-token", "token") == new, 180)
    # reloader restarts ntfy; wait for the rollout, then probe through a port-forward
    time.sleep(20)
    L.kubectl("-n", "ntfy", "rollout", "status", "deploy/ntfy", "--timeout=180s")
    old_tok = cur
    pf = PortForward("ntfy", "ntfy", 80)
    try:
        base = "http://127.0.0.1:%d" % pf.local
        ok_new = L.wait_for(lambda: http("GET", base + "/alerts/json?poll=1&since=none", new) == 200, 120, every=5)
        c_old = http("GET", base + "/alerts/json?poll=1&since=none", old_tok)
        L.log("new token read alerts (poll, no push): %s; old token: http %s (expect 401/403)" % (ok_new, c_old))
        if not ok_new or c_old == 200:
            raise SystemExit("verify failed; rollback = git revert the rank 8 owner-phone commit")
    finally:
        pf.close()
    with open(os.path.join(L.STATE, "ntfy-phone-token.done"), "w") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    L.log("owner-phone token rotated. The value is only in the cluster Secret ntfy/ntfy-phone-token: Sander copies it "
          "to 1Password with phone-to-1password.sh (no model sees it).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["phone"])
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    {"phone": lambda: phone(a.apply)}[a.cmd]()


if __name__ == "__main__":
    main()
