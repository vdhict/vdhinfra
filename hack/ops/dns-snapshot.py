#!/usr/bin/env python3
"""DNS snapshot and compare around an external-dns change (tsk-2026-12-21-119). Read-only.

snapshot: (a) the names external-dns acts on, from `kubectl get` (HTTPRoute hostnames, DNSEndpoint dnsNames, Services
with an external-dns hostname annotation), and (b) the live DNS answers (A, AAAA, CNAME) for each name from the
internal resolver and, for names that are public (route on the envoy-external gateway, or a DNSEndpoint), from a
public resolver. Saved as JSON, mode 600, outside the repo (default ~/.local/state/dns-snapshot/). Only counts are
printed, never names.
compare: reads two snapshots (default: the newest two, or --before/--after) and lists lost, changed and added names
(counts on stdout; names only with --show-names, for a terminal, not a PR).
Exit 0 = equal; 1 = any loss or change, or any name not measured; 2 = usage error. A resolver or API that did not
answer is "not measured", never "equal". No DNS provider credentials are used or needed.
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys

STATE = os.path.expanduser("~/.local/state/dns-snapshot")
# external-dns-cloudflare-external watches envoy-external; envoy-gezin is probed publicly too (read-only, harmless)
PUBLIC_GATEWAYS = ("envoy-external", "envoy-gezin")
HOST_ANN = re.compile(r"external-dns[^/]*/hostname$")
NOT_MEASURED = "NOT_MEASURED"


def kubectl_json(kind, run=subprocess.run):
    p = run(["kubectl", "get", kind, "-A", "-o", "json"], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"kubectl get {kind.split('.')[0]} failed")
    return json.loads(p.stdout)["items"]


def collect_names(routes, endpoints, services):
    """-> {name: {"public": bool, "sources": [..]}}"""
    out = {}

    def add(name, public, src):
        name = name.strip().lower().rstrip(".")
        if not name or name.startswith("*"):
            return
        e = out.setdefault(name, {"public": False, "sources": []})
        e["public"] = e["public"] or public
        if src not in e["sources"]:
            e["sources"].append(src)

    for r in routes:
        parents = [p.get("name") for p in r.get("spec", {}).get("parentRefs", [])]
        pub = any(p in PUBLIC_GATEWAYS for p in parents)
        for h in r.get("spec", {}).get("hostnames", []) or []:
            add(h, pub, "httproute")
    for d in endpoints:
        for ep in d.get("spec", {}).get("endpoints", []) or []:
            add(ep.get("dnsName", ""), True, "dnsendpoint")
    for s in services:
        for k, v in (s.get("metadata", {}).get("annotations") or {}).items():
            if HOST_ANN.search(k):
                for h in v.split(","):
                    add(h, False, "service")
    return out


def parse_dig(text):
    """-> (status, sorted answers). status is the DNS rcode or None when there was no header."""
    m = re.search(r"status: (\w+)", text)
    status = m.group(1) if m else None
    ans = []
    for line in text.splitlines():
        if line.startswith(";") or not line.strip():
            continue
        f = line.split()
        if len(f) >= 5 and f[3] in ("A", "AAAA", "CNAME"):
            ans.append(f"{f[3]} {f[4].lower().rstrip('.')}")
    return status, sorted(set(ans))


def query(name, resolver, run=subprocess.run):
    """Answers for A and AAAA (CNAMEs show in the chain). Any failed query, SERVFAIL or timeout -> NOT_MEASURED."""
    allans = []
    for rtype in ("A", "AAAA"):
        try:
            p = run(["dig", f"@{resolver}", "+noall", "+comments", "+answer", "+time=3", "+tries=2", name, rtype],
                    capture_output=True, text=True, timeout=20)
        except Exception:
            return NOT_MEASURED
        status, ans = parse_dig(p.stdout)
        if p.returncode != 0 or status not in ("NOERROR", "NXDOMAIN"):
            return NOT_MEASURED
        allans += ans
    return sorted(set(allans))


def take(internal, public_resolver, run=subprocess.run, now=None):
    routes = kubectl_json("httproute", run)
    endpoints = kubectl_json("dnsendpoints.externaldns.k8s.io", run)
    services = kubectl_json("service", run)
    names = collect_names(routes, endpoints, services)
    recs = {}
    for n, meta in sorted(names.items()):
        rec = {"public": meta["public"], "sources": sorted(meta["sources"]), "internal": query(n, internal, run)}
        rec["public_answer"] = query(n, public_resolver, run) if meta["public"] else None
        recs[n] = rec
    return {"taken": (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "names": recs}


def counts(snap):
    n = snap["names"]
    return {"names": len(n), "public": sum(1 for r in n.values() if r["public"]),
            "not_measured": sum(1 for r in n.values() if NOT_MEASURED in (r["internal"], r["public_answer"])),
            "no_internal_answer": sum(1 for r in n.values() if r["internal"] == []),
            "from_routes": sum(1 for r in n.values() if "httproute" in r["sources"]),
            "from_dnsendpoints": sum(1 for r in n.values() if "dnsendpoint" in r["sources"]),
            "from_services": sum(1 for r in n.values() if "service" in r["sources"])}


def compare(before, after):
    b, a = before["names"], after["names"]
    lost = sorted(set(b) - set(a))
    added = sorted(set(a) - set(b))
    changed, unmeasured = [], set()
    for side in (b, a):
        for n, r in side.items():
            if NOT_MEASURED in (r["internal"], r["public_answer"]):
                unmeasured.add(n)
    for n in sorted(set(a) & set(b)):
        if n in unmeasured:
            continue
        if any(b[n][k] != a[n][k] for k in ("internal", "public_answer")):
            changed.append(n)
    rc = 1 if (lost or changed or unmeasured) else 0
    return {"lost": lost, "changed": changed, "added": added, "not_measured": sorted(unmeasured)}, rc


def save(snap, path):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(snap, f, indent=1, sort_keys=True)
    os.chmod(path, 0o600)


def load(path):
    with open(path) as f:
        return json.load(f)


def default_internal():
    try:
        for line in open("/etc/resolv.conf"):
            if line.startswith("nameserver"):
                return line.split()[1]
    except OSError:
        pass
    return ""


def main(argv=None, run=subprocess.run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--label", default="snap")
    s.add_argument("--dir", default=STATE)
    s.add_argument("--internal-resolver", default=os.environ.get("DNSSNAP_INTERNAL") or default_internal())
    s.add_argument("--public-resolver", default=os.environ.get("DNSSNAP_PUBLIC", "1.1.1.1"))  # privacy-ok: public resolver of Cloudflare, not ours
    c = sub.add_parser("compare")
    c.add_argument("--dir", default=STATE)
    c.add_argument("--before")
    c.add_argument("--after")
    c.add_argument("--show-names", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "snapshot":
            if not a.internal_resolver:
                print("not measured: no internal resolver known (set --internal-resolver)")
                return 1
            snap = take(a.internal_resolver, a.public_resolver, run)
            path = os.path.join(a.dir, f"{snap['taken'].replace(':', '')}-{a.label}.json")
            if os.path.exists(path):
                path = path[:-5] + f"-{os.getpid()}.json"
            save(snap, path)
            cn = counts(snap)
            print(f"saved {path} (mode 600)")
            print(json.dumps(cn, sort_keys=True))
            return 1 if cn["not_measured"] or not snap["names"] else 0
        files = sorted(glob.glob(os.path.join(a.dir, "*.json")), key=os.path.getmtime)
        before = a.before or (files[-2] if len(files) >= 2 else None)
        after = a.after or (files[-1] if files else None)
        if not before or not after:
            print("not measured: need two snapshots")
            return 2
        res, rc = compare(load(before), load(after))
        print(json.dumps({k: len(v) for k, v in res.items()}, sort_keys=True))
        if a.show_names:
            for k, v in res.items():
                for n in v:
                    print(f"{k}: {n}")
        print("EQUAL" if rc == 0 else "NOT EQUAL (loss, change or not measured)")
        return rc
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as e:
        print(f"not measured: {type(e).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
