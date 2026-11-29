#!/usr/bin/env python3
"""Counts only. argv: prompt-controle path, live term file, generic-source files..., -- test SOUL files...
Splits live terms that hit a test SOUL into: also in the generic (non-family) template sources vs not."""
import importlib.machinery, importlib.util, sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("pc", sys.argv[1])
spec = importlib.util.spec_from_loader("pc", loader); pc = importlib.util.module_from_spec(spec); loader.exec_module(pc)
terms = pc.laad_termen(Path(sys.argv[2]))
i = sys.argv.index("--")
generic = "\n".join(pc.normaal(Path(f).read_text(encoding="utf-8", errors="replace")) for f in sys.argv[3:i])
tests = {f: [pc.normaal(r) for r in Path(f).read_text(encoding="utf-8").splitlines()] for f in sys.argv[i + 1:]}
hit = [t for t in terms if any(pc.term_re(t).search(r) for rs in tests.values() for r in rs)]
in_gen = [t for t in hit if pc.term_re(t).search(generic)]
rest = [t for t in hit if t not in in_gen]
print(f"live_terms={len(terms)} hitting_test_souls={len(hit)} also_in_generic_sources={len(in_gen)} remainder={len(rest)}")
Path(sys.argv[2] + ".remainder").write_text("\n".join(rest) + "\n")
Path(sys.argv[2] + ".remainder").chmod(0o600)
Path(sys.argv[2] + ".generic").write_text("\n".join(in_gen) + "\n")
Path(sys.argv[2] + ".generic").chmod(0o600)
