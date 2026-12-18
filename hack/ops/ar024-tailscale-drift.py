#!/usr/bin/env python3
"""ar-024 C1 (chg-2026-11-18-001, Argus wq-319): daily drift check of the headscale + Mac tailscale invariants.

ar-024 accepts that uid 501 on the Mini and the Studio can change local tailscale prefs through the LocalAPI, because
enforcement sits in headscale. Its condition is a daily check of exactly these invariants against a recorded baseline
(ar024-tailscale-drift-baseline.json, next to this file):
  1. headscale policy: sha256 of `headscale policy get` (raw bytes; any edit to the ACL/policy is drift);
  2. headscale route/tag list: every node that carries a tag, an approved route or an advertised (available) route,
     as given_name + sorted tags + approved routes + available routes (`headscale nodes list -o json`);
  3. Mac prefs on vdhmini01 (local) and vdhllmsrv01 (ssh studio-host, existing key): AdvertiseRoutes, AdvertiseTags,
     RunSSH, RouteAll, CorpDNS, ExitNodeID, ExitNodeIP from `tailscale debug prefs`.

Read-only: kubectl exec runs only `headscale policy get` and `headscale nodes list`; no new credential (existing
kubeconfig, reached through the existing `mini-host` self-SSH alias because of macOS Local Network Privacy under
launchd, + existing Studio SSH key). A value that cannot be measured counts as drift (fail closed).
Exit 0 = all match -> `pka-alert --ok ar024-tailscale-drift`; exit 1 = drift or unmeasurable -> one line per finding
on stdout + a pka-alert alert (pka-alert clamps to silent 23:00-07:00, AGR-074). No secret is read or printed.

A changed baseline is a new ar-024 review (Argus), never an automatic re-record. `--print-current` prints what was
measured in baseline format, for that review.

usage:
  ar024-tailscale-drift.py                 # check + alert/stamp
  ar024-tailscale-drift.py --no-alert      # check only
  ar024-tailscale-drift.py --print-current # print measured state as JSON (no alert, no stamp)
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
WIRE = "ar024-tailscale-drift"
BASELINE = os.environ.get("AR024_BASELINE") or os.path.join(HERE, "ar024-tailscale-drift-baseline.json")
KUBECTL = os.environ.get("AR024_KUBECTL")                       # overrides: tests only
KUBECTL_INSTALLS = os.path.expanduser("~/.local/share/mise/installs/aqua-kubernetes-kubernetes-kubectl")
SELF_SSH = "mini-host"  # existing self alias (BatchMode, own key); see kubectl_cmd()
TAILSCALE = os.environ.get("AR024_TAILSCALE") or "tailscale"
SSH = os.environ.get("AR024_SSH") or "ssh"
NS, DEPLOY, CONTAINER = "network", "deploy/headscale", "app"
STUDIO_ALIAS = "studio-host"
PREF_KEYS = ["AdvertiseRoutes", "AdvertiseTags", "RunSSH", "RouteAll", "CorpDNS", "ExitNodeID", "ExitNodeIP"]
REF = "ar-024 C1, chg-2026-11-18-001"


LAST_ERR = {}


def run(cmd, timeout=60):
    """Never raises; returns (rc, stdout bytes). The last stderr line (error text only, e.g. a dial error) is kept
    for the UNMEASURED finding, cut to 160 chars."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=REPO)
        lines = [l for l in p.stderr.decode(errors="replace").splitlines() if l.strip() and "mise WARN" not in l]
        LAST_ERR["tail"] = lines[-1][:160] if lines else ""
        return p.returncode, p.stdout
    except Exception as e:  # noqa: BLE001 - timeout, missing binary
        LAST_ERR["tail"] = type(e).__name__
        return 127, f"{type(e).__name__}".encode()


def kubectl_cmd():
    """Under launchd, macOS Local Network Privacy blocks the mise kubectl from the on-link API VIP (EHOSTUNREACH,
    measured 2026-12-18 for 1.36.2 and 1.37.1). /usr/bin/ssh is exempt, and a process started by sshd is too, so the
    job runs the newest installed kubectl through the existing self-SSH alias. No new key or token."""
    if KUBECTL:
        return [KUBECTL]
    vers = []
    for v in os.listdir(KUBECTL_INSTALLS):
        parts = v.split(".")
        if len(parts) == 3 and all(x.isdigit() for x in parts) and os.access(os.path.join(KUBECTL_INSTALLS, v, "kubectl"), os.X_OK):
            vers.append(tuple(int(x) for x in parts))
    if not vers:
        raise RuntimeError("no kubectl under mise installs")
    exe = os.path.join(KUBECTL_INSTALLS, ".".join(map(str, max(vers))), "kubectl")
    return ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", SELF_SSH, exe]


def headscale(*args):
    return run([*kubectl_cmd(), "-n", NS, "exec", DEPLOY, "-c", CONTAINER, "--", "headscale", *args])


def measure_policy():
    rc, out = headscale("policy", "get")
    if rc != 0 or not out.strip():
        raise RuntimeError(f"headscale policy get rc={rc} {LAST_ERR.get('tail', '')}")
    return hashlib.sha256(out).hexdigest()


def measure_nodes():
    rc, out = headscale("nodes", "list", "-o", "json")
    if rc != 0:
        raise RuntimeError(f"headscale nodes list rc={rc} {LAST_ERR.get('tail', '')}")
    nodes = json.loads(out)
    if not isinstance(nodes, list) or not nodes:
        raise RuntimeError("headscale nodes list: empty or not a list")
    res = []
    for n in nodes:
        tags = sorted(n.get("tags") or [])
        appr = sorted(n.get("approved_routes") or [])
        avail = sorted(n.get("available_routes") or [])
        if tags or appr or avail:
            res.append({"node": n.get("given_name"), "tags": tags, "approved_routes": appr, "available_routes": avail})
    return sorted(res, key=lambda x: str(x["node"]))


def parse_prefs(out):
    t = out.decode(errors="replace")
    i = t.find("{")  # the CLI may print a version-skew warning line first
    if i < 0:
        raise RuntimeError("tailscale debug prefs: no JSON")
    d = json.loads(t[i:])
    return {k: d.get(k) for k in PREF_KEYS}


def measure_mac(host):
    if host == "vdhmini01":
        rc, out = run([TAILSCALE, "debug", "prefs"])
    else:
        rc, out = run([SSH, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", STUDIO_ALIAS,
                       "PATH=/opt/homebrew/bin:/usr/local/bin:$PATH tailscale debug prefs"], timeout=60)
    if rc != 0:
        raise RuntimeError(f"tailscale debug prefs on {host} rc={rc}")
    return parse_prefs(out)


def measure():
    cur, errs = {}, []
    for key, fn in (("policy_sha256", measure_policy), ("nodes", measure_nodes)):
        try:
            cur[key] = fn()
        except Exception as e:  # noqa: BLE001
            errs.append(f"UNMEASURED {key}: {e}")
    cur["mac_prefs"] = {}
    for host in ("vdhmini01", "vdhllmsrv01"):
        try:
            cur["mac_prefs"][host] = measure_mac(host)
        except Exception as e:  # noqa: BLE001
            errs.append(f"UNMEASURED mac_prefs.{host}: {e}")
    return cur, errs


def compare(base, cur):
    diffs = []
    if "policy_sha256" in cur and cur["policy_sha256"] != base["policy_sha256"]:
        diffs.append(f"DRIFT policy_sha256 {base['policy_sha256'][:16]} -> {cur['policy_sha256'][:16]}")
    if "nodes" in cur and cur["nodes"] != base["nodes"]:
        b = {x["node"]: x for x in base["nodes"]}
        c = {x["node"]: x for x in cur["nodes"]}
        for name in sorted(set(b) | set(c), key=str):
            if b.get(name) != c.get(name):
                diffs.append(f"DRIFT node {name}: {json.dumps(b.get(name))} -> {json.dumps(c.get(name))}")
    for host, bp in base["mac_prefs"].items():
        cp = cur.get("mac_prefs", {}).get(host)
        if cp is None:
            continue  # already reported as UNMEASURED
        for k in PREF_KEYS:
            if cp.get(k) != bp.get(k):
                diffs.append(f"DRIFT mac_prefs.{host}.{k}: {json.dumps(bp.get(k))} -> {json.dumps(cp.get(k))}")
    return diffs


def pka_alert(*args):
    exe = os.environ.get("AR024_ALERT") or shutil.which("pka-alert") or os.path.expanduser("~/pka-alert/bin/pka-alert")
    if os.access(exe, os.X_OK):
        subprocess.run([exe, *args], timeout=60, check=False)
        return True
    print("ALERT-ROUTE-MISSING " + " ".join(args))
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-alert", action="store_true")
    ap.add_argument("--print-current", action="store_true")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    print(f"{now:%Y-%m-%dT%H:%M:%SZ} {WIRE} RUN")
    cur, errs = measure()
    if a.print_current:
        print(json.dumps(cur, indent=2, sort_keys=True))
        for e in errs:
            print(e)
        return 1 if errs else 0
    with open(BASELINE) as f:
        base = json.load(f)
    findings = errs + compare(base, cur)
    for line in findings:
        print(line)
    print(f"result: {'DRIFT' if findings else 'ok'} ({len(findings)} finding(s); baseline {base.get('recorded_at')})")
    if a.no_alert:
        return 1 if findings else 0
    if findings:
        kinds = sorted({f.split()[1].split(".")[0].split(":")[0] for f in findings})
        pka_alert(WIRE, "ar-024 tailscale/headscale drift",
                  f"{len(findings)} finding(s) in {', '.join(kinds)} (see ~/Library/Logs/pka-ar024-tailscale-drift.log; {REF})")
        return 1
    pka_alert("--ok", WIRE)
    return 0


def guarded_main():
    """Anything unexpected (missing baseline, bad JSON) -> exit 1 with an alert, never a silent pass."""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001
        print(f"FAIL unexpected {type(e).__name__}: {e}")
        if "--no-alert" not in sys.argv and "--print-current" not in sys.argv:
            try:
                pka_alert(WIRE, "ar-024 drift check crashed", f"{type(e).__name__} (see log; {REF})")
            except Exception:  # noqa: BLE001
                print("ALERT-ROUTE-FAILED")
        return 1


if __name__ == "__main__":
    sys.exit(guarded_main())
