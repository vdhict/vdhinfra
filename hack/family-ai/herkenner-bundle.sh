#!/usr/bin/env bash
# One-off (tsk-2026-11-28-202): the crisis recogniser misses a dying wish with a word in between.
#   hack/family-ai/herkenner-bundle.sh <1|2|3|4|test|test-kind> <family-ai-cluster checkout>
# The LIVE bundle with only the recogniser files replaced, and only where the live file is byte-equal to the
# previous family-ai-cluster version (cada5a2); an older gezin copy gets only the regex lines; anything else is refused. Nothing else of main comes along.
# Reversible: git revert of the commit. Prints file names only.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"; SRC="${2:-}"; OLD=cada5a2; NEW=fb5a946
case "$N" in 1|2|3|4|test|test-kind) ;; *) die "usage: $0 <1|2|3|4|test|test-kind> <source checkout>";; esac
ROOT="$(git rev-parse --show-toplevel)"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
D="$TMP/deliv/profiel-$N"
mkdir -p "$D"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$D" || die "cannot read the live bundle"
rm -f "$D/SHA256SUMS"
allow=""
for pair in plugins/webeerlijk/__init__.py:plugin/webeerlijk/__init__.py \
            plugins/gezin/__init__.py:plugin/gezin/__init__.py \
            plugins/model-providers/family-cloud/gezin_detector.py:plugin/gezin/__init__.py; do
  f="${pair%%:*}"; s="${pair#*:}"
  [ -f "$D/$f" ] || continue
  git -C "$SRC" show "$OLD:$s" > "$TMP/oud" || die "old source unreadable"
  git -C "$SRC" show "$NEW:$s" > "$TMP/nieuw" || die "new source unreadable"
  cmp -s "$D/$f" "$TMP/nieuw" && { echo "already new: $f"; continue; }
  if [ "$f" = plugins/gezin/__init__.py ] && ! cmp -s "$D/$f" "$TMP/oud"; then
    # profiles 2 and 3 carry an older copy that family-cloud still loads as its recogniser: patch the regex lines only
    python3 -I - "$D/$f" "$TMP/oud" "$TMP/nieuw" <<'PY' || die "recogniser patch refused: $f"
import difflib, sys
live, oud, nieuw = (open(p, encoding="utf-8").read().splitlines(True) for p in sys.argv[1:4])
ops = [o for o in difflib.SequenceMatcher(None, oud, nieuw, autojunk=False).get_opcodes() if o[0] != "equal"]
if len(ops) != 1 or ops[0][0] != "replace" or ops[0][2] - ops[0][1] != 1 or live.count(oud[ops[0][1]]) != 1:
    sys.exit("hunk does not fit")
i = live.index(oud[ops[0][1]])
live[i:i + 1] = nieuw[ops[0][3]:ops[0][4]]
open(sys.argv[1], "w", encoding="utf-8").write("".join(live))
PY
    echo "regex lines patched in older copy: $f"; allow="$allow $f"; continue
  fi
  cmp -s "$D/$f" "$TMP/oud" || die "live file is not the previous source version: $f"
  cp "$TMP/nieuw" "$D/$f"; allow="$allow $f"
done
[ -n "$allow" ] || die "nothing to change"
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
ALLOW_BUNDLE_CHANGE="$allow" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
