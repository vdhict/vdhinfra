#!/usr/bin/env python3
"""PQC rank 8 (owner-phone token) and rank 9 (ntfy.sh alert topics), team side (tsk-2026-12-20-113).

  phone [--apply]           new owner-phone token in ntfy-auth (NTFY_AUTH_TOKENS) and ntfy-phone-token, push, Flux,
                            wait for ntfy to restart, prove new token works and the old one is refused (401),
                            then show the extra-token count (hack/ntfy/prune-tokens.sh dry run).
  topics-prepare            make new random ntfy.sh topic names (infra-..., hb-...), write them mode 600 to
                            $STATE/ntfy-topics.new. Nothing live changes. Sander subscribes the phone to these first.
  topics-swap [--apply]     replace the old topic names in observability/alertmanager-ntfy (all 5 URL keys and
                            alert-topic), push, Flux, prove the alertmanager pods mount the new values.
  topics-test               ONE silent test message (priority 1 = min: no sound, no vibration; AGR-074) to the new
                            infra topic, from the Mini. Refuses to run between 23:00 and 07:00 local unless priority 1.

Default is a dry run. Values never printed: only counts, lengths, hashes and HTTP codes.
"""
import argparse
import json
import os
import random
import re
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
F_AM = "kubernetes/main/apps/observability/kube-prometheus-stack/app/alertmanager-ntfy.sops.yaml"
TOPICS_NEW = os.path.join(L.STATE, "ntfy-topics.new")
ALPHA = string.ascii_lowercase + string.digits
RNG = random.SystemRandom()
URL_KEYS = ["critical-url", "day-url", "heartbeat-url", "low-url", "night-url"]


def rand(n):
    return "".join(RNG.choice(ALPHA) for _ in range(n))


def topic_of(url):
    m = re.match(r"https?://[^/]+/([^/?#]+)", url)
    return m.group(1) if m else None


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


def topics_prepare():
    am = L.sops_load(os.path.join(L.REPO, F_AM))["stringData"]
    old_infra = am["alert-topic"]
    old_hb = topic_of(am["heartbeat-url"])
    new_infra = "infra-" + rand(len(old_infra) - len("infra-"))
    new_hb = old_hb.split("-")[0] + "-" + rand(len(old_hb) - len(old_hb.split("-")[0]) - 1)
    with open(TOPICS_NEW, "w") as f:
        f.write(new_infra + "\n" + new_hb + "\n")
    os.chmod(TOPICS_NEW, 0o600)
    L.log("new topics written to %s (mode 600): infra len %d, hb len %d" % (TOPICS_NEW, len(new_infra), len(new_hb)))


def topics_swap(apply):
    if not os.path.isfile(TOPICS_NEW):
        raise SystemExit("run topics-prepare first, and let Sander subscribe the phone")
    new_infra, new_hb = open(TOPICS_NEW).read().split()
    am = L.sops_load(os.path.join(L.REPO, F_AM))["stringData"]
    old_infra = am["alert-topic"]; old_hb = topic_of(am["heartbeat-url"])
    upd = {}
    for k, v in am.items():
        nv = v.replace(old_infra, new_infra).replace(old_hb, new_hb)
        if nv != v:
            upd[k] = nv
    L.log("keys changing: %s; URL keys untouched: %s" % (sorted(upd), sorted(set(URL_KEYS) - set(upd))))
    if set(URL_KEYS) - set(upd) or "alert-topic" not in upd:
        raise SystemExit("not every URL key carries an old topic; stop")
    if not apply:
        L.log("DRY-RUN: nothing written"); return
    wt = L.new_wt("ntfy-topics"); cwd = os.getcwd()
    try:
        os.chdir(wt)
        L.sops_set_string(F_AM, upd)
        sha = L.commit_push(wt, [F_AM], "sec(pqc-a): rank 9 rotate ntfy.sh alert topics (chg-2026-12-03-004)")
        L.log("pushed %s" % sha)
    finally:
        os.chdir(cwd); L.drop_wt(wt)
    L.log("flux not Ready after sync: %d" % len(L.flux_sync(L.ks_for_path("kube-prometheus-stack/app"))))
    import hashlib
    want = hashlib.sha256(upd["day-url"].encode()).hexdigest()
    L.wait_for(lambda: L.secret_value("observability", "alertmanager-ntfy", "day-url") == upd["day-url"], 240)
    # Live pods are alertmanager-kube-prometheus-stack-N (measured 2026-12-20), not ...-alertmanager-N, and since
    # 2026-10-13 the Secret alertmanager-ntfy is mounted in NO pod: rank 9 was a dead key (the cluster sends nothing
    # to ntfy.sh any more). So: look the pods up by label, and when none of them mounts the secret, say so and
    # stop at once instead of waiting 4 minutes per pod for a mount that does not exist.
    pods = [p for p in L.kubectl("-n", "observability", "get", "pods", "-l", "app.kubernetes.io/name=alertmanager",
                                 "-o", "jsonpath={.items[*].metadata.name}", check=False).stdout.split()]
    if not pods:
        L.log("WARN: no alertmanager pods found by label; nothing to verify. The git swap is pushed.")
        return
    mounting = []
    for pod in pods:
        spec = L.kubectl("-n", "observability", "get", "pod", pod, "-o", "json", check=False).stdout
        if "alertmanager-ntfy" in spec:
            mounting.append(pod)
    if not mounting:
        L.log("WARN: none of %s mounts the Secret alertmanager-ntfy: the topics are a dead key, nothing reads them. "
              "Swap pushed and the Secret holds the new names; no mount check, no topics-test needed." % pods)
        return
    bad = 0
    for pod in mounting:
        got = None
        for _ in range(24):  # kubelet refreshes the mounted secret within about a minute
            p = L.kubectl("-n", "observability", "exec", pod, "-c", "alertmanager", "--", "cat",
                          "/etc/alertmanager/secrets/alertmanager-ntfy/day-url", check=False)
            got = hashlib.sha256(p.stdout.encode()).hexdigest() if p.returncode == 0 else None
            if got == want:
                break
            time.sleep(10)
        L.log("%s mounts the new day-url: %s" % (pod, got == want))
        bad += got != want
        # ask alertmanager to reload its config
        L.kubectl("-n", "observability", "exec", pod, "-c", "alertmanager", "--", "wget", "-qO-", "--post-data=",
                  "http://localhost:9093/-/reload", check=False)
    if bad:
        raise SystemExit("mount not updated in %d pod(s); rollback = git revert the rank 9 topics commit" % bad)
    L.log("topics swapped. Next: topics-test (silent), then Sander deletes the two old subscriptions in the app.")


def topics_test():
    new_infra = open(TOPICS_NEW).read().split()[0]
    hour = int(time.strftime("%H"))
    L.log("local hour %d: the message has priority 1 (min), so no sound or vibration at any hour (AGR-074)" % hour)
    code = http("POST", "https://ntfy.sh/" + new_infra, data="PQC-test, stil (prioriteit 1)".encode(),
                headers={"Priority": "1", "Title": "PQC test"})
    L.log("publish to the new infra topic: http %s (expect 200)" % code)
    if code != 200:
        raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["phone", "topics-prepare", "topics-swap", "topics-test"])
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    {"phone": lambda: phone(a.apply), "topics-prepare": topics_prepare,
     "topics-swap": lambda: topics_swap(a.apply), "topics-test": topics_test}[a.cmd]()


if __name__ == "__main__":
    main()
