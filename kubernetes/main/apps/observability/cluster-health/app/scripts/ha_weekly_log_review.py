#!/usr/bin/env python3
"""Weekly HA log review (wq-258). Counts only: errors/warnings per logger,
entities unavailable > 24 h, automations with errors/overlap. Never emits
log message text (only logger names, levels, entity ids, counts).

Sources: Loki (HA container logs), HA REST /api/states (read-only, same
HA_TOKEN the other cluster-health jobs use). Delivery: HA persistent_notification,
same route as ops_digest.py. DRY_RUN=1 prints the report and posts nothing."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

LOKI_URL = os.environ.get("LOKI_URL", "http://loki.observability.svc.cluster.local:3100")
HA_URL = os.environ.get("HA_URL", "")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
DAYS = int(os.environ.get("REVIEW_DAYS", "7"))
DRY_RUN = os.environ.get("DRY_RUN", "") not in ("", "0", "false")
SEL = '{namespace="home-automation",app="home-assistant"}'
# Domains whose entity ids can carry a person name: never listed.
SKIP_DOMAINS = {"person", "device_tracker"}
MAX_ROWS = 12
LOG_RE = r"(?P<lvl>WARNING|ERROR|CRITICAL) \([^)]*\) \[(?P<logger>[^\]]+)\]"


def log(m: str) -> None:
    print(m, file=sys.stderr, flush=True)


def loki_vector(q: str) -> list[dict]:
    url = f"{LOKI_URL}/loki/api/v1/query?" + urllib.parse.urlencode({"query": q})
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)["data"]["result"]


def integration(logger: str) -> str:
    m = re.match(r"(?:homeassistant\.components|custom_components)\.([a-z0-9_]+)", logger)
    if m:
        return m.group(1)
    m = re.match(r"homeassistant\.(helpers|core|loader|config_entries|setup)", logger)
    return f"core:{m.group(1)}" if m else logger.split(".")[0]


def log_counts() -> list[tuple[str, str, int]]:
    q = (f'sum by (lvl,logger) (count_over_time({SEL} | regexp `{LOG_RE}` '
         f'| lvl!="" [{DAYS}d]))')
    agg: dict[tuple[str, str], int] = {}
    for s in loki_vector(q):
        k = (integration(s["metric"]["logger"]), s["metric"]["lvl"])
        agg[k] = agg.get(k, 0) + int(float(s["value"][1]))
    return sorted(((i, l, n) for (i, l), n in agg.items()), key=lambda x: -x[2])


def automation_issues() -> list[tuple[str, str, int]]:
    q = (f'sum by (lvl,auto) (count_over_time({SEL} | regexp `{LOG_RE}` '
         f'| logger=~"homeassistant.components.(automation|script)" '
         f'| regexp `(?P<auto>(automation|script)\\.[a-z0-9_]+)` | auto!="" [{DAYS}d]))')
    out = [(s["metric"]["auto"], s["metric"]["lvl"], int(float(s["value"][1])))
           for s in loki_vector(q)]
    return sorted(out, key=lambda x: -x[2])


def unavailable_24h() -> tuple[int, dict[str, int], list[str]]:
    req = urllib.request.Request(f"{HA_URL}/api/states",
                                 headers={"Authorization": f"Bearer {HA_TOKEN}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        states = json.load(r)
    now = datetime.now(timezone.utc)
    ids = []
    for s in states:
        if s.get("state") != "unavailable":
            continue
        try:
            ts = datetime.fromisoformat(s["last_changed"].replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001
            continue
        if (now - ts).total_seconds() > 86400:
            ids.append((s["entity_id"], ts))
    dom: dict[str, int] = {}
    for e, _ in ids:
        d = e.split(".", 1)[0]
        dom[d] = dom.get(d, 0) + 1
    listed = [e for e, _ in sorted(ids, key=lambda x: x[1]) if e.split(".", 1)[0] not in SKIP_DOMAINS]
    return len(ids), dom, listed


def build() -> tuple[str, dict]:
    counts = log_counts()
    autos = automation_issues()
    n_un, dom, listed = unavailable_24h() if (HA_URL and HA_TOKEN) else (-1, {}, [])
    L = [f"HA log review, last {DAYS} days ({datetime.now().strftime('%Y-%m-%d')})", "",
         "Errors/warnings per integration/logger (top):"]
    tot = {"ERROR": 0, "WARNING": 0, "CRITICAL": 0}
    for _, l, n in counts:
        tot[l] += n
    L.append(f"- totals: ERROR {tot['ERROR']}, WARNING {tot['WARNING']}, CRITICAL {tot['CRITICAL']}")
    L += [f"- {i} [{l}]: {n}" for i, l, n in counts[:MAX_ROWS]]
    L += ["", "Automations/scripts with errors or warnings (run failures, overlap):"]
    L += [f"- {a} [{l}]: {n}" for a, l, n in autos[:MAX_ROWS]] or ["- none"]
    L += ["", "Entities unavailable > 24 h:"]
    if n_un < 0:
        L.append("- skipped (no HA_URL/HA_TOKEN)")
    else:
        L.append(f"- total {n_un}; by domain: " +
                 ", ".join(f"{d} {n}" for d, n in sorted(dom.items(), key=lambda x: -x[1])))
        L += [f"- {e}" for e in listed[:30]]
        if len(listed) > 30:
            L.append(f"- (+{len(listed) - 30} more)")
    raw = {"log_groups": len(counts), "totals": tot, "automation_rows": len(autos),
           "unavailable_24h": n_un}
    return "\n".join(L), raw


def post(title: str, message: str) -> None:
    body = {"title": title, "message": message,
            "notification_id": "ha_weekly_log_review_" + datetime.now().strftime("%Y%m%d")}
    req = urllib.request.Request(
        f"{HA_URL}/api/services/persistent_notification/create", method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            log(f"ha_weekly_log_review: HA persistent_notification {r.status}")
    except Exception as e:  # noqa: BLE001
        log(f"ha_weekly_log_review: HA POST failed: {type(e).__name__}")


def main() -> int:
    if "--dry-run" in sys.argv:
        globals()["DRY_RUN"] = True
    report, raw = build()
    print(report)
    log(f"summary: {json.dumps(raw)}")
    if DRY_RUN:
        log("dry-run: nothing posted")
        return 0
    if HA_URL and HA_TOKEN:
        post("HA weekly log review", report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
