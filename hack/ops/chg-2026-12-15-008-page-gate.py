"""chg-2026-12-15-008: counts-only gate over a generated overview page. Prints counts, never content.

  python3 -I chg-2026-12-15-008-page-gate.py <page.html> <family-terms-file>
1 client terms: the keyed v2 list via pka-chase client_filter (PKA_CLIENT_FILTER_DIR / PKA_CLIENT_TERMS; fail closed).
2 family terms: whole-word, the owner word (sha256 prefix 88a1092514) allowed.
3 active content (Argus C4): <meta http-equiv, <script, <iframe, <frame, <object, <embed, <form, <base, <link,
  <svg, on*= event attributes, javascript:/data: URLs, and any href/src/action/srcset/url() with an absolute URL
  (scheme:// or protocol-relative //). The page is static HTML with inline CSS; none of these belong in it.
Every check runs on the raw text AND on the HTML-decoded text (html.unescape until stable, so &#104;ttps:// and
&amp;#104; are caught; Argus B2); the higher count of the two is reported. Plain prose such as "data: ..." is a
known false positive: it fails closed (the page goes stale, nothing leaks).
Exit 0 only when all three counts are 0.
"""
import hashlib
import html
import os
import re
import sys

sys.path.insert(0, os.environ.get("PKA_CLIENT_FILTER_DIR") or os.path.expanduser("~/Code/pka-wires/chase/bin"))
import client_filter as cf  # noqa: E402

OWNER = "88a1092514"
ACTIVE = [
    re.compile(r"<\s*meta\b[^>]*http-equiv", re.I),
    re.compile(r"<\s*(script|iframe|frame|object|embed|form|base|link|svg)\b", re.I),
    re.compile(r"\son[a-z]+\s*=", re.I),
    re.compile(r"(javascript|vbscript|data)\s*:", re.I),
    re.compile(r"\b(href|src|action|srcset|formaction|poster|background)\s*=\s*[\"']?\s*([a-z][a-z0-9+.-]*:|//)", re.I),
    re.compile(r"url\(\s*[\"']?\s*([a-z][a-z0-9+.-]*:|//)", re.I),
    re.compile(r"@import", re.I),
]

terms = cf.load_terms(os.environ.get("PKA_CLIENT_TERMS") or os.path.expanduser("~/.config/pka-chase/v2/client-terms.sha256"))
raw = open(sys.argv[1], encoding="utf-8", errors="replace").read()
decoded = raw
for _ in range(5):
    nxt = html.unescape(decoded)
    if nxt == decoded:
        break
    decoded = nxt
words = [w.strip().lower() for w in open(sys.argv[2], encoding="utf-8").read().splitlines() if w.strip()]


def counts(text):
    lines = text.splitlines()
    client = sum(1 for line in lines if cf.hits(line, terms))
    family = 0
    for line in lines:
        low = line.lower()
        for w in words:
            if hashlib.sha256(w.encode()).hexdigest().startswith(OWNER):
                continue
            if re.search(r"(?<![0-9a-z])" + re.escape(w) + r"(?![0-9a-z])", low):
                family += 1
    active = sum(len(p.findall(text)) for p in ACTIVE)
    return client, family, active


a, b = counts(raw), counts(decoded)
client, family, active = (max(x, y) for x, y in zip(a, b))
print(f"client_hits={client} family_hits={family} active_hits={active}")
sys.exit(1 if client or family or active else 0)
