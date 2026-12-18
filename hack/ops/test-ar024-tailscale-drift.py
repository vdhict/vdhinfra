#!/usr/bin/env python3
"""Offline tests for ar024-tailscale-drift.py (ar-024 C1). No cluster, no SSH, no tailscale, no secrets.

Fake kubectl / tailscale / ssh / pka-alert (shell + Python, state in a JSON file in a temp dir) stand in.
Cases: clean -> exit 0 + one --ok stamp; policy edit, new tag, advertised route, Mac RunSSH/AdvertiseRoutes/ExitNode
-> exit 1 + one alert, no stamp; kubectl down / Studio unreachable / garbage JSON -> exit 1 (fail closed);
--no-alert never alerts or stamps; missing baseline -> exit 1 + crash alert.
Run: python3 -I hack/ops/test-ar024-tailscale-drift.py
"""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(HERE, "ar024-tailscale-drift.py")

POLICY = b'{\n  // test policy\n  "grants": []\n}\n'
PREFS = {"ControlURL": "https://hs.example", "AdvertiseRoutes": None, "AdvertiseTags": None, "RunSSH": False,
         "RouteAll": False, "CorpDNS": False, "ExitNodeID": "", "ExitNodeIP": "", "WantRunning": True}
NODES = [
    {"given_name": "gezin-router", "tags": ["tag:gezinrouter"], "approved_routes": ["172.16.2.253/32"],
     "available_routes": ["172.16.2.253/32"], "user": {"name": "x"}},
    {"given_name": "vdhmini01", "tags": ["tag:agenthost"], "approved_routes": [], "available_routes": []},
    {"given_name": "phone", "tags": [], "approved_routes": [], "available_routes": []},
]

FAKE = r'''#!/usr/bin/env python3
import json, os, sys
st = json.load(open(os.environ["FAKE_STATE"]))
me = os.path.basename(sys.argv[0])
a = sys.argv[1:]
if me == "kubectl":
    if st.get("kubectl_down"):
        sys.stderr.write("connection refused\n"); sys.exit(1)
    if a[-2:] == ["policy", "get"]:
        sys.stdout.write(st["policy"]); sys.exit(0)
    if "nodes" in a:
        sys.stdout.write(st.get("nodes_raw") or json.dumps(st["nodes"])); sys.exit(0)
    sys.exit(2)
if me == "tailscale":
    print('Warning: client version "x" != tailscaled server version "y"')
    print(json.dumps(st["prefs_mini"])); sys.exit(0)
if me == "ssh":
    if st.get("studio_down"):
        sys.exit(255)
    print(json.dumps(st["prefs_studio"])); sys.exit(0)
sys.exit(3)
'''
FAKE_ALERT = '#!/bin/sh\necho "$@" >> "$FAKE_ALERTS"\n'


def baseline():
    pick = lambda p: {k: p.get(k) for k in ["AdvertiseRoutes", "AdvertiseTags", "RunSSH", "RouteAll", "CorpDNS",
                                            "ExitNodeID", "ExitNodeIP"]}
    nodes = [{"node": n["given_name"], "tags": sorted(n["tags"]), "approved_routes": sorted(n["approved_routes"]),
              "available_routes": sorted(n["available_routes"])}
             for n in NODES if n["tags"] or n["approved_routes"] or n["available_routes"]]
    return {"recorded_at": "test", "policy_sha256": hashlib.sha256(POLICY).hexdigest(),
            "nodes": sorted(nodes, key=lambda x: x["node"]),
            "mac_prefs": {"vdhmini01": pick(PREFS), "vdhllmsrv01": pick(PREFS)}}


def state(**kw):
    st = {"policy": POLICY.decode(), "nodes": copy.deepcopy(NODES), "prefs_mini": dict(PREFS),
          "prefs_studio": dict(PREFS)}
    st.update(kw)
    return st


def run(tmp, st, *args, base=True):
    sp = os.path.join(tmp, "state.json")
    json.dump(st, open(sp, "w"))
    bp = os.path.join(tmp, "baseline.json")
    if base:
        json.dump(baseline(), open(bp, "w"))
    else:
        bp = os.path.join(tmp, "absent.json")
    al = os.path.join(tmp, "alerts.txt")
    open(al, "w").close()
    env = dict(os.environ, FAKE_STATE=sp, FAKE_ALERTS=al, AR024_BASELINE=bp,
               AR024_KUBECTL=os.path.join(tmp, "kubectl"), AR024_TAILSCALE=os.path.join(tmp, "tailscale"),
               AR024_SSH=os.path.join(tmp, "ssh"), AR024_ALERT=os.path.join(tmp, "pka-alert"))
    p = subprocess.run([sys.executable, "-I", JOB, *args], capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout, [l for l in open(al).read().splitlines() if l]


def main():
    fails = 0

    def check(name, cond, detail=""):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
        fails += 0 if cond else 1

    with tempfile.TemporaryDirectory() as tmp:
        for exe in ("kubectl", "tailscale", "ssh"):
            with open(os.path.join(tmp, exe), "w") as f:
                f.write(FAKE)
            os.chmod(os.path.join(tmp, exe), 0o755)
        with open(os.path.join(tmp, "pka-alert"), "w") as f:
            f.write(FAKE_ALERT)
        os.chmod(os.path.join(tmp, "pka-alert"), 0o755)

        rc, out, al = run(tmp, state())
        check("clean -> exit 0 + one ok stamp", rc == 0 and al == ["--ok ar024-tailscale-drift"], f"{rc} {al} {out}")

        def drift(name, st, needle):
            rc, out, al = run(tmp, st)
            ok = (rc == 1 and len(al) == 1 and al[0].startswith("ar024-tailscale-drift ") and needle in out
                  and not any(x.startswith("--ok") for x in al))
            check(name, ok, f"{rc} {al} {out}")

        drift("policy edit -> drift", state(policy=POLICY.decode() + " "), "DRIFT policy_sha256")
        n = copy.deepcopy(NODES); n[2]["tags"] = ["tag:agenthost"]
        drift("new tagged node -> drift", state(nodes=n), "DRIFT node phone")
        n = copy.deepcopy(NODES); n[1]["available_routes"] = ["0.0.0.0/0"]
        drift("advertised route (unapproved) -> drift", state(nodes=n), "DRIFT node vdhmini01")
        n = copy.deepcopy(NODES); n[0]["approved_routes"] = []
        drift("route approval removed -> drift", state(nodes=n), "DRIFT node gezin-router")
        drift("Mini RunSSH -> drift", state(prefs_mini=dict(PREFS, RunSSH=True)), "DRIFT mac_prefs.vdhmini01.RunSSH")
        drift("Studio AdvertiseRoutes -> drift", state(prefs_studio=dict(PREFS, AdvertiseRoutes=["10.0.0.0/8"])),
              "DRIFT mac_prefs.vdhllmsrv01.AdvertiseRoutes")
        drift("Studio exit node -> drift", state(prefs_studio=dict(PREFS, ExitNodeID="abc")),
              "DRIFT mac_prefs.vdhllmsrv01.ExitNodeID")
        drift("Mini CorpDNS -> drift", state(prefs_mini=dict(PREFS, CorpDNS=True)), "CorpDNS")
        drift("kubectl down -> fail closed", state(kubectl_down=True), "UNMEASURED policy_sha256")
        drift("Studio unreachable -> fail closed", state(studio_down=True), "UNMEASURED mac_prefs.vdhllmsrv01")
        drift("garbage nodes JSON -> fail closed", state(nodes_raw="<html>502</html>"), "UNMEASURED nodes")
        drift("empty node list -> fail closed", state(nodes_raw="[]"), "UNMEASURED nodes")

        rc, out, al = run(tmp, state(prefs_mini=dict(PREFS, RunSSH=True)), "--no-alert")
        check("--no-alert drift -> exit 1, no alert/stamp", rc == 1 and al == [], f"{rc} {al}")
        rc, out, al = run(tmp, state(), "--no-alert")
        check("--no-alert clean -> exit 0, no stamp", rc == 0 and al == [], f"{rc} {al}")
        rc, out, al = run(tmp, state(), "--print-current")
        check("--print-current -> exit 0, no alert/stamp, prints hash",
              rc == 0 and al == [] and hashlib.sha256(POLICY).hexdigest() in out, f"{rc} {al}")
        rc, out, al = run(tmp, state(), base=False)
        check("missing baseline -> exit 1 + crash alert", rc == 1 and len(al) == 1 and "crashed" in al[0], f"{rc} {al}")

    print(f"{'ALL PASS' if not fails else f'{fails} FAILED'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
