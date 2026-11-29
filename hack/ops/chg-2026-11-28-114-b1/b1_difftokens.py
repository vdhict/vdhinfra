#!/usr/bin/env python3
"""Counts only. Live p3 SOUL on stdin; argv: test-kind SOUL, test adult SOUL. Lines are paired by index (same length).
Family-value tokens = word tokens (>=2 chars, incl. digits) on a differing live line that are NOT on the paired test line."""
import re, sys, unicodedata
def n(s): return "".join(c for c in unicodedata.normalize("NFKD", s).lower() if not unicodedata.combining(c))
W = re.compile(r"[\w'-]{2,}")
live = sys.stdin.buffer.read().decode("utf-8").splitlines()
tk = open(sys.argv[1], encoding="utf-8").read().splitlines()
ad = open(sys.argv[2], encoding="utf-8").read()
assert len(live) == len(tk), "length differs"
toks = set()
pairs = [(a, b) for a, b in zip(live, tk) if a != b]
for a, b in pairs:
    toks |= set(W.findall(n(a))) - set(W.findall(n(b)))
alltest = n("\n".join(tk) + "\n" + ad)
found = [t for t in toks if re.search(r"(?<![\w])" + re.escape(t) + r"(?![\w])", alltest)]
print(f"differing_line_pairs={len(pairs)} live_only_tokens={len(toks)} of_which_found_anywhere_in_test_souls={len(found)}")
for t in found: print("  found token length", len(t), "is_digit", t.isdigit())
