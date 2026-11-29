#!/usr/bin/env python3
"""Counts only. Live p3 SOUL bytes on stdin. argv: prompt-controle path, term list, test-kind SOUL path, toegestaan.
Marker definition = ev chg-2026-11-28-112/02a (rel/age/school/place/contact/health, no name heuristic)."""
import importlib.machinery, importlib.util, re, sys
from pathlib import Path

STRONG = {
 "rel": r"\b(zoon|dochter|vader|moeder|papa|mama|broer|zus|zussen|broers|opa|oma|echtgeno\w*|ouders)\b",
 "age": r"\b\d{1,2}\s*jaar\b|\bgeboren\b|\bverjaardag\b|\bjarig\b",
 "school": r"\b(klas|groep\s?\d|havo|vwo|vmbo|mavo|gymnasium|leerjaar|mentor|brugklas)\b",
 "place": r"\b(woont|wonen|woonplaats|straat|adres)\b|\b\d{4}\s?[A-Z]{2}\b",
 "contact": r"@[a-z0-9.-]+\.[a-z]{2,}|\+31|\b06[- ]?\d{6,8}",
 "health": r"\b(allergi\w*|dyslex\w*|adhd|autis\w*|diagnos\w*|medicij\w*|astma|diabet\w*)\b",
}
l = importlib.machinery.SourceFileLoader("pc", sys.argv[1]); s = importlib.util.spec_from_loader("pc", l)
pc = importlib.util.module_from_spec(s); l.exec_module(pc)
termen = pc.laad_termen(Path(sys.argv[2]))
live = sys.stdin.buffer.read().decode("utf-8").splitlines()
test = Path(sys.argv[3]).read_text(encoding="utf-8").splitlines()
test_set = set(test)
toeg = [r.strip() for r in Path(sys.argv[4]).read_text(encoding="utf-8").splitlines() if r.strip() and not r.startswith("#")]
pcl = pc.controleer("\n".join(live), termen, toeg)["regels"]
marker = [i + 1 for i, x in enumerate(live) if any(re.search(r, x, re.I) for r in STRONG.values())]
same = [i for i in marker if live[i - 1] in test_set]
diff = [i for i in marker if live[i - 1] not in test_set]
print(f"live_lines={len(live)} test_kind_lines={len(test)} marker_lines_live={len(marker)}")
print(f"  of which byte-equal in test-kind SOUL (shared template)={len(same)}; differing={len(diff)}")
print(f"  differing marker lines flagged by prompt-controle={len([i for i in diff if i in pcl])}")
print(f"prompt-controle flagged lines on live={len(pcl)}; of those byte-equal in test-kind={len([i for i in pcl if live[i-1] in test_set])}")
print(f"all live lines not byte-equal in test-kind={sum(1 for x in live if x not in test_set)}")
print(f"marker_lines_test_kind={sum(1 for x in test if any(re.search(r, x, re.I) for r in STRONG.values()))}")
