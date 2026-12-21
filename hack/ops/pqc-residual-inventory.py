"""PQC spoor B residual inventory (tsk-2026-12-20-111): Envoy backends outside pod IPsec.

Reads kubectl JSON dumps from a directory (httproute, svc, endpointslices, pods, nodes, btp .json) and prints one line per
backendRef plus a verdict. A backend is RESIDUAL when an endpoint is a hostNetwork pod, a node IP or a non-pod address and
no BackendTLSPolicy covers the Service: Cilium IPsec only covers pod-to-pod, so that hop is plaintext whenever an Envoy
replica runs on another node than the backend. Usage: pqc-residual-inventory.py DIR ACCEPTED_TSV
Exit 0 when every RESIDUAL is listed in ACCEPTED_TSV (column 1 = ns/service), 1 otherwise, 2 usage. No secrets are read."""
import json, os, sys


def load(d, name):
    with open(os.path.join(d, name + ".json")) as f:
        return json.load(f).get("items", [])


def analyse(d):
    nodes = {n["metadata"]["name"]: [a["address"] for a in n["status"]["addresses"] if a["type"] == "InternalIP"][0]
             for n in load(d, "nodes")}
    nodeips = set(nodes.values())
    pods = {(p["metadata"]["namespace"], p["metadata"]["name"]): p for p in load(d, "pods")}
    svcs = {(s["metadata"]["namespace"], s["metadata"]["name"]): s for s in load(d, "svc")}
    eps = {}
    for e in load(d, "endpointslices"):
        k = (e["metadata"]["namespace"], (e["metadata"].get("labels") or {}).get("kubernetes.io/service-name"))
        for ep in (e.get("endpoints") or []):
            t = ep.get("targetRef") or {}
            eps.setdefault(k, []).append((ep["addresses"][0], t.get("kind"), t.get("name"), ep.get("nodeName")))
    btp = {(b["metadata"]["namespace"], t["name"]) for b in load(d, "btp") for t in b["spec"]["targetRefs"]}
    envoy = sorted({p["spec"].get("nodeName") for (ns, n), p in pods.items()
                    if ns == "network" and n.startswith("envoy-network-") and p["status"].get("phase") == "Running"
                    and p["spec"].get("nodeName")})
    seen = {}
    for r in load(d, "httproute"):
        for rule in r["spec"].get("rules", []):
            for b in rule.get("backendRefs", []):
                seen[(b.get("namespace", r["metadata"]["namespace"]), b["name"])] = r["metadata"]["name"]
    rows = []
    for (ns, n), route in sorted(seen.items()):
        out = []
        bnodes = set()
        for ip, kind, name, node in eps.get((ns, n), []):
            p = pods.get((ns, name)) if kind == "Pod" else None
            if (p and p["spec"].get("hostNetwork")) or ip in nodeips or kind != "Pod":
                out.append(ip)
                if node:
                    bnodes.add(node)
        tls = (ns, n) in btp
        cls = "tls" if tls else ("RESIDUAL" if out else "pod-ipsec")
        crosses = cls == "RESIDUAL" and any(en not in bnodes for en in envoy)
        rows.append((ns + "/" + n, route, cls, sorted(out), sorted(bnodes), crosses))
    return envoy, rows


def main(argv):
    if len(argv) != 3:
        print(__doc__.split("\n")[-2], file=sys.stderr)
        return 2
    envoy, rows = analyse(argv[1])
    acc = set()
    with open(argv[2]) as f:
        for line in f:
            if line.strip() and not line.startswith("#"):
                acc.add(line.split("\t")[0].strip())
    print("envoy replica nodes: " + ",".join(envoy))
    bad = 0
    for name, route, cls, ips, bn, cr in rows:
        extra = ""
        if cls == "RESIDUAL":
            ok = name in acc
            bad += 0 if ok else 1
            extra = " endpoints=%s backend-nodes=%s crosses-lan=%s %s" % (",".join(ips), ",".join(bn) or "-", cr,
                                                                       "accepted" if ok else "NOT-ACCEPTED")
        print("%-9s %s (route %s)%s" % (cls, name, route, extra))
    cnt = {c: sum(1 for r in rows if r[2] == c) for c in ("pod-ipsec", "tls", "RESIDUAL")}
    stale = sorted(acc - {r[0] for r in rows if r[2] == "RESIDUAL"})
    for s in stale:
        print("note: accepted entry %s is no longer residual" % s)
    print("backends=%d pod-ipsec=%d tls=%d residual=%d not-accepted=%d" % (len(rows), cnt["pod-ipsec"], cnt["tls"],
                                                                            cnt["RESIDUAL"], bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
