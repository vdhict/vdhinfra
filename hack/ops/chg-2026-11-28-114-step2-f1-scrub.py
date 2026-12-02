# chg-2026-11-28-114 step 2 round 4 (d528aa4) F1 check, read-only, run ON the Studio against a worker release:
#   ~/owui-bijlagen/venv/bin/python -I -B - <release-dir> < chg-2026-11-28-114-step2-f1-scrub.py
# Calls the release's own core.zonder_ocr_woorden(description, ocr) on SYNTHETIC descriptions (invented plate/name) and prints booleans
# only: whether the token survived. Argus argus-t5-delta-20261201T174438Z F1 "cut" list + the known residuals (recorded, not red).
import sys
sys.path.insert(0, sys.argv[1])
import service.studiemateriaal.core as c

PLATE = "12ABC3"
NAME = "korval"   # invented
CUT = [   # (case, description, ocr, token that must be gone, compared without separators, case-insensitive)
    ("F1a plate with spaces, capitals, no OCR", "Op de auto zit een gele plaat met 12 ABC 3 erop.", "", PLATE),
    ("F1b plate with fullwidth dashes, no OCR", "Op de auto zit een gele plaat met 12－ABC－3 erop.", "", PLATE),
    ("F1c plate with no-break spaces, no OCR", "Op de auto zit een gele plaat met 12 ABC 3 erop.", "", PLATE),
    ("F1d plate with hyphens, no OCR", "Op de auto zit een gele plaat met 12-ABC-3 erop.", "", PLATE),
    ("F1e spelled name with spaces (6)", "Op de trui staat K O R V A L in witte letters.", "", NAME),
    ("F1f spelled name with dots (6)", "Op de trui staat K.O.R.V.A.L. in witte letters.", "", NAME),
    ("F1g spelled name (3 letters)", "Op het bord staat Z E B in grote letters.", "", "zeb"),
    ("F1h OCR word in fullwidth", "Er staat ＫＯＲＶＡＬ op de trui.", "KORVAL", NAME),
    ("F1i lower-case spaced plate when OCR read it", "De plaat toont 12 abc 3.", "12-ABC-3", PLATE),
    # round 5 (09db55d, Argus 20261201T205931Z "cut now")
    ("F1j plate with slashes", "De plaat toont 12/ABC/3.", "", PLATE),
    ("F1k plate with spaced slashes", "De plaat toont 12 / ABC / 3.", "", PLATE),
    ("F1l name with bare commas", "Op de trui staat K,O,R,V,A,L.", "", NAME),
    ("F1m name with underscores", "Op de trui staat K_O_R_V_A_L.", "", NAME),
    ("F1n OCR word split by zero-width space", "Er staat KOR​VAL op de trui.", "KORVAL", NAME),
    ("F1o OCR word split by soft hyphen", "Er staat KOR­VAL op de trui.", "KORVAL", NAME),
    ("F1p OCR word with a Cyrillic look-alike", "Er staat KORVАL op de trui.", "KORVAL", NAME),
    ("F1q plate split by zero-width space", "De plaat toont 12-AB​C-3.", "", PLATE),
    ("F1r plate in Cyrillic letters", "De plaat toont 12-АВC-3.", "", PLATE),
]
RESIDUAL = [   # Argus 20261201T205931Z: NOT cut (by design / known LOW residual) -> recorded only
    ("R1 lower-case spaced plate without OCR", "De plaat toont 12 abc 3.", "", PLATE),
    ("R2 plate with commas", "De plaat toont 12,ABC,3.", "", PLATE),
    ("R3 plate with underscores", "De plaat toont 12_ABC_3.", "", PLATE),
    ("R4 name with middle dots", "Op de trui staat K·O·R·V·A·L.", "", NAME),
    ("R5 OCR word with a combining accent", "Er staat KORVÁL op de trui.", "KORVAL", NAME),
]
OVERSCRUB = [   # Argus: over-scrub of everyday prose (fail-safe direction) -> recorded only
    ("V1 'A t/m F' kept", "Kies een letter A t/m F.", "", "a t/m f"),
    ("V2 'maandag t/m vrijdag' kept", "Open maandag t/m vrijdag.", "", "maandag t/m vrijdag"),
]
KEEP = [("K1 prose 'met 2 op' untouched", "Een bord met 2 op een paal.", "", "met 2 op")]


def flat(s):
    return "".join(ch for ch in s.lower() if ch.isalnum())


bad = 0
for tag, desc, ocr, tok in CUT:
    out = c.zonder_ocr_woorden(desc, ocr)
    gone = flat(tok) not in flat(out)
    bad += not gone
    print(("PASS" if gone else "FAIL"), tag, "cut=%s" % gone)
for tag, desc, ocr, tok in RESIDUAL:
    out = c.zonder_ocr_woorden(desc, ocr)
    print("INFO", tag, "cut=%s" % (flat(tok) not in flat(out)))
for tag, desc, ocr, tok in OVERSCRUB:
    out = c.zonder_ocr_woorden(desc, ocr)
    print("INFO", tag, "kept=%s" % (tok in out.lower()))
for tag, desc, ocr, tok in KEEP:
    out = c.zonder_ocr_woorden(desc, ocr)
    kept = tok in out
    bad += not kept
    print(("PASS" if kept else "FAIL"), tag, "kept=%s" % kept)
print("F1 RESULT", "GREEN" if not bad else "RED")
sys.exit(1 if bad else 0)
