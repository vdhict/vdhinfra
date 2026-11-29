"""Counts only: each text member of a decrypted bundle (stdin JSON from sops) vs prompt-controle + final list."""
import base64, importlib.machinery, importlib.util, io, json, sys, tarfile
from pathlib import Path
l = importlib.machinery.SourceFileLoader("pc", sys.argv[1]); s = importlib.util.spec_from_loader("pc", l)
pc = importlib.util.module_from_spec(s); l.exec_module(pc)
T = pc.laad_termen(Path(sys.argv[2]))
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
for m in t.getmembers():
    if not m.isfile() or m.name.endswith(".py") or m.name in ("SHA256SUMS",): continue
    x = t.extractfile(m).read().decode("utf-8", "replace")
    r = pc.controleer(x, T, [])
    print(f"{m.name}: term={r['term_treffers']} pattern={sum(r['patroon_treffers'].values())} lines={len(r['regels'])}")
