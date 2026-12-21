#!/usr/bin/env python3
"""chg-2026-12-21-014 (Heph, run 2026-12-21): read collaborator `pka-mini-read` on VDHICT/docx-render and
VDHICT/passkey-point-construction-kit, so the Mini's wires-branch-waiting can fetch them (measured 05:01: "not authorized
to read"). Same route, readback and undo as chg-2026-11-04-006, whose functions this reuses: CLI token deleted in a
finally block (401), API permission before/after, ls-remote via forge-read, and a real push via forge-read that the
pre-receive hook must decline. The probe push uses each repo's own local clone; no content is printed.
Usage: chg-2026-12-21-014-forge-read-docx-ppck.py [--undo]   Nothing secret is printed.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("grant", os.path.join(HERE, "chg-2026-11-04-006-forge-read-passkey.py"))
grant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grant)

grant.CHG = "chg-2026-12-21-014"
grant.REPOS = ["VDHICT/docx-render", "VDHICT/passkey-point-construction-kit"]
# push_probe fetches `main` of REPOS[0] into the probe dir: use that repo's own clone
os.path.expanduser = lambda p, _real=os.path.expanduser: _real("~/Code/pka-wires/docx-render") if p == "~/Code/pka-wires/passkey-point" else _real(p)

if __name__ == "__main__":
    grant.main()
