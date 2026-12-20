#!/usr/bin/env python3
"""tsk-2026-12-20-147: the one fixed "really stuck" check for Flux.

A Kustomization or HelmRelease is stuck when it is not suspended, its Ready condition is not True, the reason is not
DependencyNotReady (a wait on a parent; a missing Ready condition counts as not ready since creation), and the Ready condition has not changed
for MINUTES (default 20). An ExternalSecret is stuck when Ready is not True for MINUTES. Dependents waiting on a
stuck parent are only counted. The same rule runs in Prometheus as FluxResourceStuck (flux-alerts).
Usage: flux-stuck.py [--minutes N] [--json FILE]   (FILE: kubectl JSON instead of a live cluster, for tests)
Exit 0 nothing stuck, 1 stuck, 2 cannot read the cluster.
"""
import datetime as dt
import json
import subprocess
import sys

WAVE = {"DependencyNotReady"}


def ready(item):
    for c in item.get("status", {}).get("conditions", []) or []:
        if c.get("type") == "Ready":
            return c
    return None


def age_minutes(cond, now):
    ts = cond.get("lastTransitionTime")
    if not ts:
        return 0.0
    t = dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return (now - t).total_seconds() / 60


def evaluate(items, minutes, now):
    stuck, waiting = [], 0
    for it in items:
        kind, meta = it.get("kind"), it.get("metadata", {})
        if it.get("spec", {}).get("suspend"):
            continue
        c = ready(it)
        if c is not None and c.get("status") == "True":
            continue
        if c is None:
            c = {"reason": "NoReadyCondition", "lastTransitionTime": meta.get("creationTimestamp")}
        name = f"{kind}/{meta.get('namespace')}/{meta.get('name')}"
        if kind != "ExternalSecret" and c.get("reason") in WAVE:
            waiting += 1
            continue
        age = age_minutes(c, now)
        if age >= minutes:
            stuck.append((name, c.get("reason", ""), round(age)))
    return stuck, waiting


def main(argv):
    minutes, path = 20.0, None
    if "--minutes" in argv:
        minutes = float(argv[argv.index("--minutes") + 1])
    if "--json" in argv:
        path = argv[argv.index("--json") + 1]
    try:
        if path:
            data = json.load(open(path))
        else:
            out = subprocess.run(["kubectl", "get", "kustomizations.kustomize.toolkit.fluxcd.io,"
                                  "helmreleases.helm.toolkit.fluxcd.io,externalsecrets.external-secrets.io",
                                  "-A", "-o", "json"], capture_output=True, text=True, timeout=120, check=True)
            data = json.loads(out.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"flux-stuck: cannot read the cluster: {type(e).__name__}", file=sys.stderr)
        return 2
    stuck, waiting = evaluate(data.get("items", []), minutes, dt.datetime.now(dt.timezone.utc))
    for name, reason, age in sorted(stuck):
        print(f"STUCK {name} reason={reason} not-ready-for={age}m")
    print(f"flux-stuck: {len(stuck)} stuck (>= {minutes:g} min), {waiting} waiting on a parent on a parent")
    return 1 if stuck else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
