import re, sys, unicodedata
from pathlib import Path
def n(s): return "".join(c for c in unicodedata.normalize("NFKD", s).lower() if not unicodedata.combining(c))
W = re.compile(r"[\w'-]{2,}")
live = sys.stdin.buffer.read().decode("utf-8").splitlines()
tk = open(sys.argv[1], encoding="utf-8").read().splitlines(); ad = open(sys.argv[2], encoding="utf-8").read()
toks = set()
for a, b in zip(live, tk):
    if a != b: toks |= set(W.findall(n(a))) - set(W.findall(n(b)))
alltest = n("\n".join(tk) + "\n" + ad)
root = Path(sys.argv[3]); shared = n("\n".join(p.read_text(encoding="utf-8", errors="replace") for d in ("bin", "plugin") for p in (root / d).rglob("*") if p.is_file()) + (root / "content/leren-hermes-aanvulling.txt").read_text(encoding="utf-8"))
person = {n(x.strip()) for x in (Path.home() / ".config/family-ai-eval/termen-extra.txt").read_text(encoding="utf-8").splitlines() if x.strip()}
STOP = {"zijn", "haar", "hem", "hij", "zij", "ze", "jongen", "meisje", "zoon", "dochter"}
for t in toks:
    rx = re.compile(r"(?<![\w])" + re.escape(t) + r"(?![\w])")
    if rx.search(alltest):
        print("token: in_person_notes=%s in_shared_template_count=%d is_pronoun_or_gender_word=%s" % (t in person, len(rx.findall(shared)), t in STOP))
        if t in STOP and t not in person: print("  value=" + t)
