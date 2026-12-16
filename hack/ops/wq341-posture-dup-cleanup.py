#!/usr/bin/env python3
"""wq-341: close the duplicate posture-scan incidents of one day (dry run by default).

The pre-wq-341 scan id of a gitleaks finding contained the per-run temp clone path, so the incident summary's fid
cannot group two runs. The stable identity (rule|repo-relative file|line) is only in the scan pod log (Loki). This
script pairs, per pod, the n-th high/critical finding line with the n-th "opened incident" line (the scan writes both
in the same order; every pair is checked on the old fid), recomputes the wq-341 finding id, groups the day's open
posture incidents by it, keeps the oldest open per group and resolves the others with {"duplicate_of", "finding_id"}.

    # 1. export the day's scan log (port-forward svc/loki 33100:3100 in observability first)
    curl -s -G localhost:33100/loki/api/v1/query_range -o <scratch>/loki.json \
      --data-urlencode 'query={namespace="observability", pod=~"argus-posture-scan-.*"} |~ "argus: (finding|opened incident)"' \
      --data-urlencode start=2026-12-16T00:00:00Z --data-urlencode end=2026-12-16T23:59:59Z \
      --data-urlencode limit=5000 --data-urlencode direction=forward
    # 2. dry run (prints groups: counts, ids, check names; never a title, path or evidence text)
    python3 -I hack/ops/wq341-posture-dup-cleanup.py --loki-export <scratch>/loki.json --day 2026-12-16
    # 3. apply (one opslog.sh call per event, actor k8s-engineer)
    python3 -I hack/ops/wq341-posture-dup-cleanup.py --loki-export <scratch>/loki.json --day 2026-12-16 --apply

--resolve-baselined also resolves a kept incident whose finding is in hack/ops/posture-baseline.json (reviewed
false positive). Without it the keeper stays open: the scan no longer refreshes it (baseline = no incident).
Deletes nothing; writes only via opslog.sh.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPSLOG = Path.home() / "Code/homelab-migration/vdhinfra-opslog/hack/ops/opslog.sh"
BASELINE = ROOT / "hack/ops/posture-baseline.json"
ACTOR = "k8s-engineer"
SUMMARY = re.compile(r"posture scan (chg-\d{4}-\d{2}-\d{2}-\d{3}): ([a-z_]+) (high|critical) finding ([0-9a-f]{12})\Z")
FIND = re.compile(r"argus: finding ([0-9a-f]{12}) check=(\w+) severity=(\w+) ")
GL_EVID = re.compile(r"evidence='rule (\S+) line (\d+) fingerprint (?:/tmp/argus-[^/\s]+/)?(\S+)'")
BASELINE_BY_LOC = {(e["rule"], e["file"], e["line"]): e["finding_id"]
                   for e in json.loads(BASELINE.read_text())["findings"]}
OPENED = re.compile(r"argus: opened incident (inc-\d{4}-\d{2}-\d{2}-\d{3}) for finding ([0-9a-f]{12})")


def stable_id(check: str, old_fid: str, line: str) -> str:
    """wq-341 finding id; checks without a key keep their old id (scan.finding_id)."""
    if check != "gitleaks":
        return old_fid
    m = GL_EVID.search(line)
    if not m:
        sys.exit(f"gitleaks finding {old_fid}: no rule/line/fingerprint in the log line")
    rule, lno, fp = m.groups()
    rel = fp[: fp.rfind(f":{rule}:")]
    # C1: the scan id includes a hash of the flagged lines, which the log does not carry. A baselined
    # rule|file|line maps to its reviewed (content-bound) id; anything else groups on rule|file|line only.
    hit = BASELINE_BY_LOC.get((rule, rel, int(lno)))
    return hit or hashlib.sha256(f"gitleaks|loc|{rule}|{rel}|{lno}".encode()).hexdigest()[:12]


def inc_to_fid(loki: dict) -> dict:
    lines = sorted((v[0], s["stream"].get("pod", "?"), v[1]) for s in loki["data"]["result"] for v in s["values"])
    pods: dict = {}
    for _, pod, l in lines:
        p = pods.setdefault(pod, {"highs": [], "opened": []})
        m = FIND.search(l)
        if m and m.group(3) in ("high", "critical"):
            p["highs"].append((m.group(1), m.group(2), stable_id(m.group(2), m.group(1), l)))
        m = OPENED.search(l)
        if m:
            p["opened"].append((m.group(1), m.group(2)))
    out = {}
    for pod, p in pods.items():
        if len(p["highs"]) < len(p["opened"]):
            sys.exit(f"{pod}: more incidents than high findings in the log; export incomplete?")
        for (old, check, new), (inc, inc_old) in zip(p["highs"], p["opened"]):
            if old != inc_old:
                sys.exit(f"{pod}: order mismatch at {inc} ({inc_old} vs {old}); refusing to guess")
            out[inc] = (check, new)
    return out


def incident_state(text: str) -> "OrderedDict[str, dict]":
    st: "OrderedDict[str, dict]" = OrderedDict()
    for line in text.splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        cur = st.setdefault(e["inc"], {"status": None, "summary": None, "actor": e.get("actor"), "linked": set()})
        if (e.get("payload") or {}).get("finding_id"):
            cur["linked"].add(e["payload"]["finding_id"])
        if e.get("event") == "opened":
            cur["summary"] = (e.get("payload") or {}).get("summary")
        cur["status"] = e.get("event")
    return st


def plan(day: str, loki: dict, inc_text: str, baseline: set, resolve_baselined: bool):
    st = incident_state(inc_text)
    mapping = inc_to_fid(loki)
    days = day.split(",")
    day_incs = [i for i, c in st.items() if any(i.startswith(f"inc-{d}-") for d in days) and c["actor"] == "security-engineer"
                and SUMMARY.match(c["summary"] or "")]
    unmapped = [i for i in day_incs if i not in mapping]
    groups: "OrderedDict[str, list]" = OrderedDict()
    for i in sorted(day_incs):
        if i in mapping and st[i]["status"] not in ("resolved", "closed"):
            groups.setdefault(mapping[i][1], []).append(i)
    actions = []
    for fid, incs in groups.items():
        keep, dups = incs[0], incs[1:]
        for d in dups:
            actions.append((d, "resolved", {"duplicate_of": keep, "finding_id": fid,
                                            "reason": "wq-341 duplicate posture-scan incident"}))
        if resolve_baselined and fid in baseline:
            actions.append((keep, "resolved", {"finding_id": fid, "baseline": "hack/ops/posture-baseline.json",
                                               "reason": "wq-341 reviewed known finding (baseline)"}))
        elif (fid not in baseline and fid not in st[keep]["linked"]           # idempotent re-run
              and SUMMARY.match(st[keep]["summary"]).group(4) != fid):      # summary fid already matches
            actions.append((keep, "investigated", {"finding_id": fid,
                                                   "note": "wq-341 link: stable finding id for scan dedup"}))
    return day_incs, unmapped, groups, mapping, actions


def merge_exports(paths: list) -> dict:
    res = []
    for p in paths:
        res += json.loads(Path(p).read_text())["data"]["result"]
    return {"data": {"result": res}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loki-export", required=True, action="append", help="repeatable (one per day)")
    ap.add_argument("--day", required=True, help="YYYY-MM-DD or a comma list; groups span all given days")
    ap.add_argument("--incidents", help="incidents.jsonl (default: origin/main)")
    ap.add_argument("--resolve-baselined", action="store_true")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    if a.incidents:
        text = Path(a.incidents).read_text()
    else:
        subprocess.run(["git", "-C", str(ROOT), "fetch", "-q", "origin", "main"], check=True)
        text = subprocess.run(["git", "-C", str(ROOT), "show", "origin/main:ops/incidents.jsonl"],
                              capture_output=True, text=True, check=True).stdout
    baseline = {e["finding_id"] for e in json.loads(BASELINE.read_text())["findings"]}
    day_incs, unmapped, groups, mapping, actions = plan(a.day, merge_exports(a.loki_export), text,
                                                        baseline, a.resolve_baselined)
    print(f"posture incidents {a.day}: {len(day_incs)}; mapped via scan log: {len(day_incs) - len(unmapped)}; "
          f"unmapped (left alone): {len(unmapped)} {' '.join(unmapped)}")
    print(f"open groups by wq-341 finding id: {len(groups)}")
    for fid, incs in groups.items():
        check = mapping[incs[0]][0]
        tag = "baseline" if fid in baseline else "open"
        print(f"  {fid} {check:<13} n={len(incs)} keep {incs[0]} close {len(incs) - 1}: {' '.join(incs[1:])}  [{tag}]")
    by_kind: dict = {}
    for _, ev, p in actions:
        k = "duplicate" if "duplicate_of" in p else ("baseline" if "baseline" in p else ev)
        by_kind[k] = by_kind.get(k, 0) + 1
    print(f"actions: {by_kind} (total {len(actions)})")
    if not a.apply:
        print("dry run: nothing written (add --apply)")
        return 0
    if not OPSLOG.exists():
        sys.exit(f"missing {OPSLOG}")
    for inc, ev, p in actions:
        r = subprocess.run([str(OPSLOG), "incident", "event", inc, ev, "--actor", ACTOR, "--payload-json",
                            json.dumps(p)])
        if r.returncode:
            sys.exit(f"stopped at {inc} ({ev}): opslog.sh exit {r.returncode}; re-run is safe (closed ones skip)")
    print(f"applied {len(actions)} event(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
