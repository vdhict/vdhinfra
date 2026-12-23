#!/usr/bin/env bash
# One-off per-file change in a live family profile bundle (tsk-2026-12-22-105, tsk-2026-11-28-202, tsk-2026-11-20-121):
#   hack/family-ai/nacht2212-bundle.sh <1|2|3|4> <family-ai-cluster checkout> <old family-ai-cluster commit>
# The LIVE bundle with only: plugins/webeerlijk/__init__.py (button per turn, news search), plugins/kennis/__init__.py
# where the live bundle has it (C5), and on the children's profiles 2 and 3 the one sentence of the help-block choice
# (dying wish gets the STANDAARD block) and the 113 line in the THUIS block, in SOUL.md and cloud-SOUL.md, with the family-cloud pins recomputed.
# Reversible: git revert of the commit. Prints counts and file names only.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"; SRC="${2:-}"; OLD="${3:-}"
case "$N" in 1|2|3|4) ;; *) die "usage: $0 <1|2|3|4> <source checkout> <old commit>";; esac
[ -f "$SRC/content/leren-13.2-promptblokken.json" ] && [ -n "$OLD" ] || die "no source checkout or old commit"
ROOT="$(git rev-parse --show-toplevel)"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
D="$TMP/deliv/profiel-$N"
mkdir -p "$D"
git -C "$SRC" show "$OLD:content/leren-13.2-promptblokken.json" > "$TMP/oud.json" || die "old commit unreadable"
git -C "$SRC" show "$OLD:content/teksten.json" > "$TMP/teksten-oud.json" || die "old commit unreadable"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$D" || die "cannot read the live bundle"
rm -f "$D/SHA256SUMS"
allow=""
for f in plugins/webeerlijk/__init__.py plugins/kennis/__init__.py; do
  src="$SRC/plugin/${f#plugins/}"
  if [ -f "$D/$f" ] && ! cmp -s "$src" "$D/$f"; then cp "$src" "$D/$f"; allow="$allow $f"; fi
done
case "$N" in 2|3)
  python3 -I - "$D" "$TMP/oud.json" "$SRC/content/leren-13.2-promptblokken.json" "$TMP/teksten-oud.json" "$SRC/content/teksten.json" <<'PY' || die "help-block patch refused"
import hashlib, json, re, sys
from pathlib import Path
d = Path(sys.argv[1])
oud, nieuw = (json.load(open(p, encoding="utf-8"))["stap2_nieuw"] for p in sys.argv[2:4])
assert oud != nieuw
# the THUIS block itself also carries the 113 line: the model's choice between the blocks then cannot drop it
blok = lambda p: "\nTHUIS\n" + "\n".join("- " + r for r in json.load(open(p, encoding="utf-8"))["hulp_thuis"]) + "\n"
blok_oud, blok_nieuw = blok(sys.argv[4]), blok(sys.argv[5])
assert blok_oud != blok_nieuw and "113" in blok_nieuw
cloud = d / "plugins/model-providers/family-cloud"
settings = cloud / "settings.json"
raw = settings.read_text(encoding="utf-8")
for key, path in (("soul", d / "SOUL.md"), ("cloud_soul", cloud / "cloud-SOUL.md")):
    if not path.is_file():
        continue
    text = path.read_text(encoding="utf-8")
    if text.count(oud) != 1:
        sys.exit("%s: old sentence found %d times, expected 1" % (path.name, text.count(oud)))
    if text.count(blok_oud) != 1:
        sys.exit("%s: THUIS block found %d times, expected 1" % (path.name, text.count(blok_oud)))
    path.write_text(text.replace(oud, nieuw).replace(blok_oud, blok_nieuw), encoding="utf-8")
    pins = json.loads(raw)
    if pins.get(key + "_sha256") is None:
        continue
    new = path.read_text(encoding="utf-8").strip()
    for field, value in ((key + "_sha256", json.dumps(hashlib.sha256(new.encode()).hexdigest())), (key + "_chars", str(len(new)))):
        raw, n = re.subn(r'("%s"\s*:\s*)("[0-9a-f]*"|\d+)' % field, lambda m: m.group(1) + value, raw)
        if n != 1:
            sys.exit("pin %s not found exactly once" % field)
    print("%s: help-block sentence and THUIS block replaced, pin recomputed" % path.name)
settings.write_text(raw, encoding="utf-8")
# the gezin output filter (off with the safety net) fills the THUIS block from its own teksten.json: keep it equal
tp = d / "plugins/gezin/teksten.json"
if tp.is_file():
    live = tp.read_text(encoding="utf-8")
    regels = json.load(open(sys.argv[5], encoding="utf-8"))["hulp_thuis"]
    nieuw_regel = [r for r in regels if "113" in r]
    if len(nieuw_regel) != 1:
        sys.exit("teksten.json: expected one 113 line in the new THUIS block")
    data = json.loads(live)
    if nieuw_regel[0] not in data["hulp_thuis"]:
        data["hulp_thuis"].insert(1, nieuw_regel[0])
        tp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("gezin teksten.json: 113 line added to the THUIS block")
PY
  allow="$allow SOUL.md plugins/gezin/teksten.json plugins/model-providers/family-cloud/cloud-SOUL.md plugins/model-providers/family-cloud/settings.json";;
esac
[ -n "$allow" ] || die "nothing to change"
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
ALLOW_BUNDLE_CHANGE="$allow" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
