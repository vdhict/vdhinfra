#!/usr/bin/env python3
"""B1 reconcile, counts only. argv: prompt-controle path, live term file, repo root, out file.
Exclusion = live terms that occur in shared template/code files of the family-ai-cluster repo (bin/, plugin/,
service/, content/*.txt|*.json at top level) - text every profile shares, so not a fact about a person.
Never excludes a term from the person-note list (termen-extra.txt) or the repo profile names.
Writes the reduced live list (mode 600) to out; prints counts."""
import importlib.machinery, importlib.util, os, sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("pc", sys.argv[1])
spec = importlib.util.spec_from_loader("pc", loader); pc = importlib.util.module_from_spec(spec); loader.exec_module(pc)
live = pc.laad_termen(Path(sys.argv[2]))
root = Path(sys.argv[3])
files = [p for d in ("bin", "plugin", "service") for p in (root / d).rglob("*") if p.is_file()]
files += [p for p in (root / "content").glob("*") if p.is_file() and p.suffix in (".txt", ".json")]
shared = "\n".join(pc.normaal(p.read_text(encoding="utf-8", errors="replace")) for p in files)
protected = set(pc.laad_termen(Path.home() / ".config/family-ai-eval/termen-extra.txt"))
excl = [t for t in live if t not in protected and pc.term_re(t).search(shared)]
keep = [t for t in live if t not in excl]
fd = os.open(sys.argv[4], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write("\n".join(keep) + "\n")
print(f"shared_files={len(files)} live_terms={len(live)} excluded_as_shared_template={len(excl)} kept={len(keep)}")
