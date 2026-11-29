#!/usr/bin/env python3
"""Run Mack's bin/prompt-controle `controleer` logic on bytes from stdin (no file of family text on disk).
argv: <prompt-controle path> <term list> [<toegestaan file>]. Prints counts and line numbers only.
Exit as prompt-controle: 0 clean, 1 hits, 2 no usable list/empty input."""
import importlib.machinery, importlib.util, sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("prompt_controle", sys.argv[1])
spec = importlib.util.spec_from_loader("prompt_controle", loader)
pc = importlib.util.module_from_spec(spec)
loader.exec_module(pc)
termen = pc.laad_termen(Path(sys.argv[2]))
if len(termen) < pc.MIN_TERMEN:
    print(f"GEWEIGERD termen={len(termen)}"); sys.exit(2)
tekst = sys.stdin.buffer.read().decode("utf-8")
if not tekst.strip():
    print("GEWEIGERD leeg"); sys.exit(2)
toeg = []
if len(sys.argv) > 3:
    toeg = [r.strip() for r in Path(sys.argv[3]).read_text(encoding="utf-8").splitlines() if r.strip() and not r.startswith("#")]
r = pc.controleer(tekst, termen, toeg)
pat = sum(r["patroon_treffers"].values())
print(f"termen={r['termen']} term_treffers={r['term_treffers']} patroon_treffers={pat} regels_met_treffer={len(r['regels'])} "
      + " ".join(f"{k}={v}" for k, v in r["patroon_treffers"].items()))
if r["regels"]:
    print("regelnummers=" + ",".join(str(i) for i in sorted(r["regels"])))
sys.exit(1 if (r["term_treffers"] or pat) else 0)
