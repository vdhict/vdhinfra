"""chg-2026-12-15-008: counts-only gate over a generated overview page. Prints counts, never content.

  python3 -I chg-2026-12-15-008-page-gate.py <page.html> <family-terms-file>
Client terms: the keyed v2 list via pka-chase client_filter (fail closed). Family terms: whole-word, the owner word
(sha256 prefix 88a1092514) allowed. Exit 0 only when both counts are 0.
"""
import hashlib
import os
import re
import sys

sys.path.insert(0, os.environ.get("PKA_CLIENT_FILTER_DIR") or os.path.expanduser("~/Code/pka-wires/chase/bin"))
import client_filter as cf  # noqa: E402

OWNER = "88a1092514"
terms = cf.load_terms(os.environ.get("PKA_CLIENT_TERMS") or os.path.expanduser("~/.config/pka-chase/v2/client-terms.sha256"))
lines = open(sys.argv[1], encoding="utf-8", errors="replace").read().splitlines()
words = [w.strip().lower() for w in open(sys.argv[2], encoding="utf-8").read().splitlines() if w.strip()]
client = sum(1 for line in lines if cf.hits(line, terms))
family = 0
for line in lines:
    low = line.lower()
    for w in words:
        if hashlib.sha256(w.encode()).hexdigest().startswith(OWNER):
            continue
        if re.search(r"(?<![0-9a-z])" + re.escape(w) + r"(?![0-9a-z])", low):
            family += 1
print(f"client_hits={client} family_hits={family}")
sys.exit(1 if client or family else 0)
