# chg-2026-11-28-114 step 2 round 6 (35831e7, Argus C3): run ON the Studio: ~/owui-bijlagen/venv/bin/python -s - <release-dir> <fixture-dir> < this file
# Studio-local, read-only: per fixture PNG -> worker's sanitize() -> rebuilt vocr helper -> metrics mirroring core.layout_pagina (release argv[1]).
# Prints ids and numbers only, never OCR text. argv: release dir, fixture dir.
import sys, os, json, subprocess, statistics
rel, fx = sys.argv[1], sys.argv[2]
sys.path.insert(0, rel)
from service.owui_bijlagen import sanitize, PHOTO_MAX_SIDE
import service.studiemateriaal.core as c
vocr = os.path.expanduser("~/.local/share/studiemateriaal/prive/vocr")
print("thresholds DOC lines>=%d words>=%d | COLUMN_SHARE %.2f TOL %.2f HEIGHT_CV %.2f PAGE_AREA %.2f WIDE_GAP %.2f MAX_GAPS %d" % (
    c.DOC_MIN_LINES, c.DOC_MIN_WORDS, c.LAYOUT_COLUMN_SHARE, c.LAYOUT_COLUMN_TOL, c.LAYOUT_HEIGHT_CV, c.LAYOUT_PAGE_AREA, c.LAYOUT_WIDE_GAP, c.LAYOUT_MAX_GAPS))
meta = json.load(open(os.path.join(fx, "fixtures.json")))
allgaps = {}
for fid in sorted(meta):
    clean = sanitize(open(os.path.join(fx, fid + ".png"), "rb").read(), "image.png", PHOTO_MAX_SIDE)
    v = json.loads(subprocess.run([vocr, "-"], input=clean, capture_output=True, timeout=60, check=True).stdout.decode().strip().splitlines()[-1])
    has = "boxes" in v and "aspect" in v
    boxes = [tuple(float(x) for x in b[:4]) for b in (v.get("boxes") or []) if len(b) >= 4 and b[2] > 0 and b[3] > 0]
    r = (v["text"], float(v["conf"]), int(v.get("low", 0)), int(v["n"]), int(v.get("words", 0)), int(v.get("bad", 0))) + ((v["boxes"],) if v.get("boxes") else ())
    line = "%-12s kind=%-9s n=%3d words=%3d keys_boxes_aspect=%s boxes=%d boxes_eq_n=%s" % (fid, meta[fid]["kind"], r[3], r[4], has, len(v.get("boxes") or []), len(v.get("boxes") or []) == r[3])
    if len(boxes) >= 2:
        lefts = sorted(b[0] for b in boxes); med = statistics.median(lefts)
        col = sum(1 for x in lefts if abs(x - med) <= c.LAYOUT_COLUMN_TOL) / len(lefts)
        hs = [b[3] for b in boxes]; cv = statistics.pstdev(hs) / statistics.mean(hs)
        area = (max(b[0] + b[2] for b in boxes) - min(b[0] for b in boxes)) * (max(b[1] + b[3] for b in boxes) - min(b[1] for b in boxes))
        gaps = [round(b - a, 3) for a, b in zip(lefts, lefts[1:])]
        allgaps[fid] = gaps
        line += " col_share=%.2f height_cv=%.3f area=%.3f max_gap=%.3f gaps>%.2f=%d" % (col, cv, area, max(gaps), c.LAYOUT_WIDE_GAP, sum(g > c.LAYOUT_WIDE_GAP for g in gaps))
    line += " layout_pagina=%s document_achtig=%s" % (c.layout_pagina(v.get("boxes")) if v.get("boxes") else None, c.document_achtig(r))
    print(line)
print("GAPS (sorted nonzero left-edge jumps per image, rounded):")
for fid, g in sorted(allgaps.items()):
    print("  %-12s %s" % (fid, sorted(x for x in g if x > 0.005)))
