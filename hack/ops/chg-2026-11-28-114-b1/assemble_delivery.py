#!/usr/bin/env python3
"""chg-2026-11-28-114: assemble the test-profile delivery (layout of hack/family-ai/build-bundle.sh) in OUT.
argv: OUT, p1 decrypted-sops-json, p3 decrypted-sops-json, test-prompts dir (tp114), Mack cloud worktree, Mack repo (fac114).
Copies ONLY: config.yaml (p1 / p3, term-checked 0 hits), repo-generic plugin files (blob present in family-ai-cluster),
public data (webeerlijk plaatsen/tlds/BRONNEN). Never a family SOUL, cloud-SOUL, family settings.json or kennis bronnenlijst.
New: SOULs from bin/test-prompts, test cloud pieces from bin/test-cloud-soul, lesstof plugin from Mack's -lesstof tip,
neutral instellingen.json files. Prints names + sha prefixes only."""
import base64, hashlib, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tarfile
from pathlib import Path

OUT, P1, P3, TP, CLOUD, REPO = (Path(x) for x in sys.argv[1:7])
if OUT.exists():
    sys.exit("OUT exists (write-once)")


def members(p):
    t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.loads(p.read_text())["data"]["bundle.tar.gz"])))
    return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


def in_repo(b):
    oid = hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()
    return subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", oid], capture_output=True).returncode == 0


def put(rel, data):
    f = OUT / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)


p1, p3 = members(P1), members(P3)
GENERIC_DATA = {"plugins/webeerlijk/plaatsen.txt", "plugins/webeerlijk/tlds.txt", "plugins/webeerlijk/BRONNEN.txt"}

# --- profiel-test (adult) = profiel-1 shape ---
A = "profiel-test/"
put(A + "SOUL.md", (TP / "profiel-test/SOUL.md").read_bytes())
put(A + "config.yaml", p1["config.yaml"])
for k, v in p1.items():
    if not k.startswith("plugins/") or k.endswith("/instellingen.json"):
        continue
    assert in_repo(v) or k in GENERIC_DATA, k
    put(A + k, v)
loader = importlib.machinery.SourceFileLoader("tp", str(CLOUD / "bin/test-prompts"))
spec = importlib.util.spec_from_loader("tp", loader); tp = importlib.util.module_from_spec(spec); loader.exec_module(tp)
bl = ("BRONNENLIJST (automatisch meegegeven: de gebruiker vraagt welke teksten je hebt). Antwoord in de ik-vorm, kort, "
      "met de bron die bij de vraag hoort:\n" + tp.bronnenlijst(CLOUD / "content/test-kennis/vakkennis-test"))
put(A + "plugins/kennis/instellingen.json", json.dumps({"collecties": ["vakkennis-test"], "bronnenlijst": bl}, ensure_ascii=False).encode())
put(A + "plugins/webeerlijk/instellingen.json", json.dumps({"vooraf_zoeken": True, "namen": ["Testvolwassene", "Testkind"]}).encode())

# --- profiel-test-kind (child) = profiel-3 shape, cloud OFF ---
K = "profiel-test-kind/"
put(K + "SOUL.md", (TP / "profiel-test-kind/SOUL.md").read_bytes())
cfg = p3["config.yaml"].decode()
# huiswerk: its family collection is /prive-only and B8 allows ONE collection per test token -> not enabled for the test child
assert cfg.count('    - "huiswerk"\n') == 1
cfg = cfg.replace('    - "huiswerk"\n', "", 1)
put(K + "config.yaml", cfg.encode())
for k, v in p3.items():
    if not k.startswith("plugins/") or k.startswith("plugins/huiswerk/") or k.startswith("plugins/model-providers/family-cloud/"):
        continue
    if k == "plugins/lesstof/instellingen.json" or k == "plugins/lesstof/__init__.py":
        continue
    assert in_repo(v), k
    put(A.replace("profiel-test/", K) + k, v)
lesstof = subprocess.run(["git", "-C", str(REPO), "show", "mack/mack/2026-11-28-testprofielen-lesstof:plugin/lesstof/__init__.py"],
                         capture_output=True, check=True).stdout
put(K + "plugins/lesstof/__init__.py", lesstof)
put(K + "plugins/lesstof/instellingen.json", json.dumps({"collectie": "lesstof-profiel-test-kind"}).encode())
fc = TP / "profiel-test-kind/plugins/model-providers/family-cloud"
for f in ("__init__.py", "plugin.yaml", "cloud-SOUL.md", "settings.json"):
    put(K + "plugins/model-providers/family-cloud/" + f, (fc / f).read_bytes())
s = json.loads((fc / "settings.json").read_text())
assert s["person"] == "profiel-test-kind" and s["workspace_id"] == "", "cloud must stay off"

lines = []
for f in sorted(p for p in OUT.rglob("*") if p.is_file()):
    rel = f.relative_to(OUT).as_posix()
    lines.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {rel}")
(OUT / "SHA256SUMS").write_text("\n".join(lines) + "\n")
for l in lines:
    print(l[:8], l.split("  ", 1)[1])
