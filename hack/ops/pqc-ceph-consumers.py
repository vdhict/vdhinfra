import sys, json, re, datetime
# usage: pqc-ceph-consumers.py pods.json pvcs.json : pods that mount a Rook-Ceph PVC, with ready state (names stripped of hashes)
pods = json.load(open(sys.argv[1]))["items"]; pvcs = json.load(open(sys.argv[2]))["items"]
ceph = {(p["metadata"]["namespace"], p["metadata"]["name"]) for p in pvcs if p["spec"].get("storageClassName", "") in ("rook-ceph-block", "rook-ceph-filesystem")}
out = []
for p in pods:
    ns = p["metadata"]["namespace"]
    if ns == "ceph-pqc-test": continue
    if not any((ns, v["persistentVolumeClaim"]["claimName"]) in ceph for v in p["spec"].get("volumes", []) if "persistentVolumeClaim" in v): continue
    ph = p["status"].get("phase"); cs = p["status"].get("containerStatuses", [])
    ready = ph == "Running" and cs and all(c.get("ready") for c in cs)
    if ph == "Succeeded": continue
    age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(p["metadata"]["creationTimestamp"].replace("Z", "+00:00"))).total_seconds()
    if not ready and age < 600: continue  # a rollout by someone else in the last 10 minutes; the fresh-PVC test covers the mount path
    name = re.sub(r"-[a-z0-9]{5,10}(-[a-z0-9]{5})?$", "", p["metadata"]["name"])
    out.append(f"{ns}/{name} {'ready' if ready else 'NOTREADY'}")
print(f"consumers={len(out)}")
for l in sorted(out):
    if l.endswith("NOTREADY"): print(l)
