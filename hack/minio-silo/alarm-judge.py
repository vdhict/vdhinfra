#!/usr/bin/env python3
"""Reads gate point 7 of docs/runbooks/minio-to-silo-swap.md: holds the phases of Job mirror-alarm-1 next to what
Prometheus and Alertmanager did. Prints ALARM=PASS or ALARM=FAIL with every reason.

  alarm-judge.py <pod.json> <alerts-range.json> <marker-range.json> <alertmanager.json>...

pod.json: the pods of minio-canary. alerts-range: ALERTS{namespace="minio-canary"}. marker-range:
silo_mirror_marker_timestamp_seconds{namespace="minio-canary"}. alertmanager: snapshots of the active alerts, at least one
with each of the two alerts. The exact commands are in the runbook.
"""
import json
import re
import sys

LAG, NONE = "SiloMirrorLagging", "SiloMirrorUnmeasured"
SETTLE = 120  # seconds after a phase starts in which an alert of the phase before may still be clearing


def phases(pods):
    for pod in pods["items"]:
        for status in pod["status"].get("containerStatuses", []):
            text = (status.get("state", {}).get("terminated") or {}).get("message", "")
            if status["name"] == "driver" and text:
                if not text.startswith("MIRROR=PASS"):
                    raise SystemExit(f"ALARM=FAIL the mirror phases failed: {text[:300]}")
                return json.loads(re.search(r"^times=(.*)$", text, re.M).group(1))
    raise SystemExit("ALARM=FAIL no result of container driver in the pod file")


def series(answer):
    return [(s["metric"], [float(t) for t, _ in s["values"]]) for s in answer["data"]["result"]]


def judge(times, alerts, markers, snapshots, settle=SETTLE):
    wrong = []

    def fired(name, start, end, bucket=None):
        return sorted(t for m, ts in alerts for t in ts if m["alertname"] == name and m["alertstate"] == "firing"
                      and (bucket is None or m.get("bucket") == bucket) and start <= t <= end)

    seen = {m["bucket"] for m, ts in markers if any(times["healthy"][0] <= t <= times["healthy"][1] for t in ts)}
    if seen != {"cnpg", "forge"}:
        wrong.append(f"Prometheus had markers of {sorted(seen)} in the healthy phase: quiet would mean nothing")
    begin, last = times["healthy"][0], times["end"][1]
    for name, start, end in ((LAG, begin, times["stall"][0]), (NONE, begin + settle, times["no_metric"][0]),
                             (LAG, times["after_stall"][0] + settle, last), (NONE, times["end"][0] + settle, last)):
        found = fired(name, start, end)
        if found:
            wrong.append(f"{name} fired while all was well, first at {found[0]:.0f}")
    if fired(LAG, begin, last, "forge"):
        wrong.append(f"{LAG} fired for forge, whose mirror never stopped")
    delay = {}
    for name, phase, bucket in ((LAG, "stall", "cnpg"), (NONE, "no_metric", None)):
        found = fired(name, *times[phase], bucket)
        if found:
            delay[name] = round(found[0] - times[phase][0])
        else:
            wrong.append(f"{name} did not fire in phase {phase}")
    for name in (LAG, NONE):
        routes = {tuple(sorted(r["name"] for r in a["receivers"])) for snapshot in snapshots for a in snapshot
                  if a["labels"]["alertname"] == name and a["labels"].get("namespace") == "minio-canary"}
        if routes != {("null",)}:
            wrong.append(f"{name} in Alertmanager went to {sorted(routes) or 'no snapshot has it'}, expected null only")
    return wrong, delay


def main(paths):
    if len(paths) < 4:
        raise SystemExit(__doc__)
    pods, alerts, markers, *snapshots = [json.load(open(p)) for p in paths]
    wrong, delay = judge(phases(pods), series(alerts), series(markers), snapshots)
    for line in wrong:
        print("wrong:", line)
    print(f"ALARM={'FAIL' if wrong else 'PASS'} seconds_to_fire={json.dumps(delay)}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
