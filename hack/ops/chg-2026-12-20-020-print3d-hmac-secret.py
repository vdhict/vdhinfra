#!/usr/bin/env python3
"""chg-2026-12-20-020 (tsk-2026-10-30-010, Heph): the HMAC key for the signed HA confirmation of a team print, as one
Secret `print3d-ha-hmac` (key ha_hmac_key) byte-identical in `mypka` (print3d tick mounts it) and `home-automation`
(HA signs with it). Generated here, in memory, 32 random bytes as hex; it goes to the API server on stdin only (never
argv, never a file, never printed). Idempotent: if both Secrets exist and are equal nothing is written; if exactly one
exists the other is made equal to it; both different -> refuse.
Usage: chg-2026-12-20-020-print3d-hmac-secret.py [--check]     (--check only reports presence and equality)
Rollback: kubectl delete secret print3d-ha-hmac in both namespaces (the CronJobs are suspended; nothing mounts it yet
in home-automation).
"""
import base64
import json
import secrets
import subprocess
import sys

NS = ("mypka", "home-automation")
NAME, KEY = "print3d-ha-hmac", "ha_hmac_key"


def kc(*a, stdin=None):
    return subprocess.run(["kubectl", *a], input=stdin, capture_output=True, text=True)


def get(ns):
    p = kc("-n", ns, "get", "secret", NAME, "-o", "json")
    if p.returncode != 0:
        return None
    return json.loads(p.stdout).get("data", {}).get(KEY)


def put(ns, b64):
    doc = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": NAME, "namespace": ns, "labels": {
        "app.kubernetes.io/name": "print3d", "vdhinfra.io/change": "chg-2026-12-20-020"}}, "type": "Opaque", "data": {KEY: b64}}
    p = kc("apply", "-f", "-", stdin=json.dumps(doc))
    return p.returncode == 0


def main():
    cur = {ns: get(ns) for ns in NS}
    state = {ns: ("absent" if v is None else "present") for ns, v in cur.items()}
    print("before:", state, "equal" if cur[NS[0]] and cur[NS[0]] == cur[NS[1]] else "not-equal")
    if "--check" in sys.argv:
        return 0
    a, b = cur[NS[0]], cur[NS[1]]
    if a and b and a != b:
        print("REFUSE: both exist and differ; decide which is right first")
        return 2
    val = a or b or base64.b64encode(secrets.token_hex(32).encode()).decode()
    ok = True
    for ns in NS:
        if cur[ns] != val:
            ok = put(ns, val) and ok
    after = {ns: get(ns) for ns in NS}
    same = after[NS[0]] is not None and after[NS[0]] == after[NS[1]]
    n = len(base64.b64decode(after[NS[0]] or "")) if same else 0
    print("after: both present %s, byte-identical %s, length %d chars (value not shown)" % (all(after.values()), same, n))
    return 0 if ok and same else 1


if __name__ == "__main__":
    sys.exit(main())
