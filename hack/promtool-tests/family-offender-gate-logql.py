#!/usr/bin/env python3
"""LogQL line-filter test for Loki rule FamilyOffenderGateFailed (tsk-2026-11-20-124, Argus C6/K4).
Not deployed. Reads the rule's expr from loki-rules.yaml (via yq), extracts the |~ filter and the
| regexp stage, and checks them on synthetic fixed-token lines (no chat text), bare and with the
usual Python-logging prefixes. Both patterns only use RE2-compatible syntax, so Python re agrees.
Usage: python3 -I hack/promtool-tests/family-offender-gate-logql.py   (yq v4 on PATH)
The live end-to-end proof (one synthetic line in the test-child pod -> alert fired -> resolved)
is in the change record, not here.
"""
import json, os, re, subprocess, sys

repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
rules = os.path.join(repo, "kubernetes/main/apps/observability/loki/app/loki-rules.yaml")
expr = subprocess.run(
    ["yq", '.data["family-cloud.yaml"] | from_yaml | .groups[] | select(.name=="family-gezin-offender-gate") | .rules[0].expr', rules],
    capture_output=True, text=True, check=True).stdout
flt = re.search(r'\|~ "((?:[^"\\]|\\.)*)"', expr).group(1)
rgx = re.search(r'\| regexp "((?:[^"\\]|\\.)*)"', expr).group(1)
F, R = re.compile(flt), re.compile(rgx)

FIRE = {
    "gezin: offender gate failed; gave up after the last retry; count: 3": "gave up",
    "gezin: offender gate failed; queue full, check dropped; count: 9": "queue full",
    "gezin: offender gate restart; pending checks lost: 1; oldest age s: 0": "lost",
    "gezin: offender gate restart; pending checks lost: 12; oldest age s: 3601": "lost",
}
SILENT = [
    "gezin: offender gate failed; check kept pending; count: 1",      # a normal retry
    "gezin: offender gate restart; pending checks lost: 0; oldest age s: 0",  # nothing lost
    "gezin: offender gate failed; gave up after the last retry",      # malformed (no count)
    "route=cloud_failed profile=p3",
    "count=local:niveau1 profile=p3",
]
PREFIXES = ["", "WARNING gezin ", "2026-12-17 12:00:00,000 WARNING gezin: ", "WARNING:gezin:"]

fail = 0
for line, kind in FIRE.items():
    for p in PREFIXES:
        s = p + line
        m = R.search(s) if F.search(s) else None
        ok = m is not None and m.group("kind") == kind
        fail += not ok
        print(("PASS" if ok else "FAIL"), "fire", repr(kind), "prefix", repr(p))
for line in SILENT:
    for p in PREFIXES:
        ok = F.search(p + line) is None
        fail += not ok
        print(("PASS" if ok else "FAIL"), "silent", json.dumps(line[:48]), "prefix", repr(p))
print("FAILED" if fail else "SUCCESS", f"({fail} failures)")
sys.exit(1 if fail else 0)
