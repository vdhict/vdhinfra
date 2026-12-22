"""Proof points 1 and 2 of docs/runbooks/minio-to-silo-swap.md, on throwaway servers.

Moves the Services `switch-front` and `switch-front-lb` from MinIO to Silo and back, with the runbook's own step: the
server's pod template loses the s3-front label (fence), the data is copied through the migration Services, the other
server gets the label. writer.py writes through both addresses all the time. Any doubt is a FAIL: every check that
does not hold is named in the result. The result is the termination message of this container.
"""
import json
import os
import ssl
import sys
import time
import traceback
import urllib.request

from s3lib import S3, sha

NS = "minio-canary"
LABEL = "storage.vdhict.nl/s3-front"
SERVICES = ("switch-front", "switch-front-lb")
SERVERS = {"minio": "switch-minio", "silo": "switch-silo"}
BUCKET = "front"
API = os.environ.get("API", "https://kubernetes.default.svc")
WRITER = os.environ.get("WRITER", "http://switch-writer:8080")
TERMINATION = os.environ.get("TERMINATION", "/dev/termination-log")
TOKEN_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
HOLD = float(os.environ.get("HOLD", "120"))
TRAFFIC = float(os.environ.get("TRAFFIC", "25"))
MIN_HITS = int(os.environ.get("MIN_HITS", "10"))
facts, failures = [], []


def note(text):
    facts.append(text)
    print(text, flush=True)


def need(ok, text):
    if not ok:
        failures.append(text)
        print("FAIL", text, flush=True)
    return ok


def api(method, path, body=None):
    head = {"accept": "application/json"}
    context = None
    if API.startswith("https"):
        with open(f"{TOKEN_DIR}/token") as handle:
            head["authorization"] = "Bearer " + handle.read().strip()
        context = ssl.create_default_context(cafile=f"{TOKEN_DIR}/ca.crt")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        head["content-type"] = "application/strategic-merge-patch+json"
    call = urllib.request.Request(API + path, data=data, headers=head, method=method)
    with urllib.request.urlopen(call, timeout=15, context=context) as answer:
        return json.load(answer)


def ask(path):
    with urllib.request.urlopen(WRITER + path, timeout=20) as answer:
        return json.load(answer)


def wait(what, check, seconds=240):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if check():
                return
        except Exception as error:
            print("waiting", what, type(error).__name__, flush=True)
        time.sleep(1)
    raise RuntimeError(f"timeout waiting for {what}")


def pods(name):
    query = f"?labelSelector=app.kubernetes.io/name%3D{name}"
    return api("GET", f"/api/v1/namespaces/{NS}/pods{query}")["items"]


def settled(name, front):
    """Exactly one pod, Ready, not on its way out, with or without the front label as asked."""
    dep = api("GET", f"/apis/apps/v1/namespaces/{NS}/deployments/{name}")
    if dep["status"].get("observedGeneration") != dep["metadata"]["generation"]:
        return False
    found = pods(name)
    if len(found) != 1 or found[0]["metadata"].get("deletionTimestamp"):
        return False
    ready = any(c["type"] == "Ready" and c["status"] == "True" for c in found[0]["status"].get("conditions", []))
    return ready and (found[0]["metadata"]["labels"].get(LABEL) == "true") == front


def endpoints(service):
    """Every address behind the Service, ready or not: a fenced server must be in none of them."""
    query = f"?labelSelector=kubernetes.io/service-name%3D{service}"
    slices = api("GET", f"/apis/discovery.k8s.io/v1/namespaces/{NS}/endpointslices{query}")["items"]
    return sorted(a for s in slices for e in (s.get("endpoints") or []) for a in e["addresses"])


def set_front(server, on):
    value = "true" if on else None
    name = SERVERS[server]
    api("PATCH", f"/apis/apps/v1/namespaces/{NS}/deployments/{name}",
        {"spec": {"template": {"metadata": {"labels": {LABEL: value}}}}})
    wait(f"{server} front={on}", lambda: settled(name, on))


def client(server):
    return S3(os.environ.get(f"MIGRATE_{server.upper()}", f"{SERVERS[server]}-migrate"),
              os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"],
              int(os.environ.get(f"PORT_{server.upper()}", "9000")), timeout=20)


def contents(server):
    s3, out = client(server), {}
    for key in s3.list(BUCKET):
        status, body = s3.get(BUCKET, key)
        if status != 200:
            raise RuntimeError(f"read {server} {key}: http {status}")
        out[key] = sha(body)
    return out


def acked(entries):
    return {e[1]: e[2] for e in entries if e[5] == 200}


def serves(server, when):
    """Both Services point at exactly this server's pod."""
    ip = pods(SERVERS[server])[0]["status"]["podIP"]
    for service in SERVICES:
        need(endpoints(service) == [ip], f"{when}: {service} does not point at only the {server} pod")


def hits(entries, start, end, addr):
    return [e for e in entries if e[0] == addr and e[3] >= start and e[3] < end]


def flowing(when):
    """Both addresses acknowledge writes now."""
    start = time.time()
    time.sleep(TRAFFIC)
    entries = ask("/ledger")
    for addr in ("clusterip", "lb"):
        good = [e for e in hits(entries, start, time.time(), addr) if e[5] == 200]
        need(len(good) >= MIN_HITS, f"{when}: only {len(good)} writes acknowledged on {addr}")
        note(f"{when} {addr} acked={len(good)}")


def switch(src, dst, tag):
    serves(src, f"{tag} before")
    flowing(f"{tag} before")
    first = len(ask("/slowstate"))
    ask("/slow")
    wait("long uploads under way", lambda: len(ask("/slowstate")) == first + 2 and
         all(s["sent"] > 512 * 1024 for s in ask("/slowstate")[first:]), 60)
    running = ask("/slowstate")[first:]
    need(all(s["status"] == "running" for s in running), f"{tag}: a long upload was not running when the fence began")

    begin = time.time()
    set_front(src, False)
    wait("no endpoints", lambda: all(endpoints(s) == [] for s in SERVICES), 60)
    fenced = time.time()
    frozen = contents(src)
    time.sleep(HOLD)
    released = time.time()

    entries = ask("/ledger")
    for addr in ("clusterip", "lb"):
        tried = hits(entries, fenced, released, addr)
        through = [e for e in tried if e[5] == 200]
        need(len(tried) >= MIN_HITS, f"{tag}: only {len(tried)} attempts on {addr} while fenced")
        need(not through, f"{tag}: {len(through)} writes acknowledged on {addr} while fenced")
        note(f"{tag} fenced {addr} tried={len(tried)} acked={len(through)}")
    for state in ask("/slowstate")[first:]:
        need(str(state["status"]).startswith("error:"), f"{tag}: long upload on {state['addr']} is {state['status']}")
        note(f"{tag} long-upload {state['addr']} {state['status']} sent={state['sent'] // 1024}KiB")
    for server in SERVERS:
        need(ask(f"/reach?host={SERVERS[server]}-migrate").startswith("closed"),
             f"{tag}: the writer reaches {server} past the Services while both are fenced")

    after = contents(src)
    need(after == frozen, f"{tag}: {src} changed while fenced")
    promised = acked(entries)
    lost = [k for k, v in promised.items() if after.get(k) != v]
    need(not lost, f"{tag}: {len(lost)} acknowledged writes missing on {src}")
    need(not [k for k in after if k.startswith("slow/")], f"{tag}: an unacknowledged long upload is stored")
    source, target = client(src), client(dst)
    have = contents(dst)
    for key, digest in after.items():
        if have.get(key) != digest:
            body = source.get(BUCKET, key)[1]
            need(target.put(BUCKET, key, body) == 200, f"{tag}: copy of {key} failed")
    need(contents(dst) == after, f"{tag}: {dst} differs from {src} after the copy")

    set_front(dst, True)
    wait("endpoints back", lambda: all(len(endpoints(s)) == 1 for s in SERVICES), 60)
    opened = time.time()
    serves(dst, f"{tag} after")
    need(settled(SERVERS[src], False), f"{tag}: {src} still carries the front label")
    flowing(f"{tag} after")
    need(contents(src) == after, f"{tag}: a write landed on {src} after the switch")
    now = acked(ask("/ledger"))
    there = contents(dst)
    lost = [k for k, v in now.items() if there.get(k) != v]
    need(not lost, f"{tag}: {len(lost)} acknowledged writes missing on {dst}")
    note(f"WINDOW {tag} begin={begin:.0f} fenced={fenced:.0f} released={released:.0f} opened={opened:.0f}")
    note(f"{tag} objects={len(there)} acked={len(now)} lost={len(lost)}")


def run():
    wait("servers", lambda: settled(SERVERS["minio"], True) and settled(SERVERS["silo"], False))
    wait("writer", lambda: ask("/") == "ok")
    for server in SERVERS:
        wait(f"bucket on {server}", lambda s=server: client(s).request("PUT", f"/{BUCKET}")[0] in (200, 409), 60)
    # Control for the network policy: the writer reaches the open server directly and the fenced one not.
    need(ask("/reach?host=switch-minio-migrate") == "open", "control: the writer cannot reach the open server")
    need(ask("/reach?host=switch-silo-migrate").startswith("closed"), "control: the writer reaches fenced Silo")
    ask("/start")
    switch("minio", "silo", "to-silo")
    switch("silo", "minio", "back")
    ask("/quit")


def main():
    try:
        run()
    except Exception as error:
        traceback.print_exc()
        failures.append(f"stopped: {type(error).__name__}: {str(error)[:200]}")
    verdict = "FAIL" if failures else "PASS"
    text = "\n".join([f"SWITCH={verdict}"] + [f"FAIL {f}" for f in failures[:12]] + facts)
    with open(TERMINATION, "w") as handle:
        handle.write(text[:4000])
    print(text, flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
