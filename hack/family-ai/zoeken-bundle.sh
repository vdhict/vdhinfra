#!/usr/bin/env bash
# Open search (family-ai-cluster 3f6329a, conditions C1-C6) in one adult profile's SOPS bundle (tsk-2026-12-11-204).
#   hack/family-ai/zoeken-bundle.sh <1|4> <render-dist> [report]
#
# <render-dist> = bin/render-bundle --modus live --webzoek profiel-1 output at 3f6329a. Pattern of the canary bf467f3f: the LIVE bundle with the
# file plugins/webeerlijk/__init__.py swapped (plus the three open-search keys in its instellingen.json), then the answer-filter switch of tsk-2026-12-20-509 re-applied to it (the
# render knows nothing of it; build-bundle.sh refuses a webeerlijk without that guard). "report": names only, no build.
# Reversible: git revert of the commit. Prints counts and file names only.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"; DIST="${2:-}"; MODE="${3:-build}"
case "$N" in 1|4) ;; *) die "usage: $0 <1|4> <render-dist> [report]";; esac
[ -f "$DIST/profiel-1/plugins/webeerlijk/__init__.py" ] || die "no render at $DIST"
ROOT="$(git rev-parse --show-toplevel)"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/deliv/profiel-$N" "$TMP/live"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$TMP/live" || die "cannot read the live bundle"
if [ "$MODE" = report ]; then   # names only: live profiel-N vs the render of profiel-1 (adult, web on)
  R="$DIST/profiel-1"
  ( cd "$TMP/live"; find . -type f ! -name SHA256SUMS | sed 's|^\./||' | LC_ALL=C sort | while IFS= read -r f; do
      if [ ! -f "$R/$f" ]; then echo "only-live: $f"; elif ! cmp -s "$f" "$R/$f"; then echo "differs: $f"; fi; done
    cd "$R"; find . -type f | sed 's|^\./||' | LC_ALL=C sort | while IFS= read -r f; do [ -f "$TMP/live/$f" ] || echo "only-render: $f"; done )
  K='import json,sys;print(" ".join(sorted(json.load(open(sys.argv[1])))))'
  echo "instellingen keys live: $(python3 -I -c "$K" "$TMP/live/plugins/webeerlijk/instellingen.json")"
  echo "instellingen keys render: $(python3 -I -c "$K" "$R/plugins/webeerlijk/instellingen.json")"
  exit 0
fi
cp -R "$TMP/live/." "$TMP/deliv/profiel-$N/"; rm -f "$TMP/deliv/profiel-$N/SHA256SUMS"
F="$TMP/deliv/profiel-$N/plugins/webeerlijk/__init__.py"
cp "$DIST/profiel-1/plugins/webeerlijk/__init__.py" "$F"
python3 -I - "$F" <<'PY'
import re, sys
f = sys.argv[1]; src = open(f, encoding="utf-8").read()
pat = re.compile(r'^(    )ctx\.register_hook\("transform_llm_output", (b\.filter[^\n]*)\)$', re.M)
if len(pat.findall(src)) != 1: sys.exit("webeerlijk: transform_llm_output registration not found exactly once")
open(f, "w", encoding="utf-8").write(pat.sub(lambda m: ('    # tsk-2026-12-20-509 (AGR-044, 2026-12-21): "filter": false in instellingen.json = no answer filter\n'
    '    if _instellingen().get("filter") is not False:\n        ctx.register_hook("transform_llm_output", %s)' % m.group(2)), src))
PY
# An adult profile's settings carry the open search switch: from the --webzoek render only the keys webzoek, kind and
# blok_termen are added; live keys (namen, vooraf_zoeken, filter false of 509) stay exactly as they are.
python3 -I - "$TMP/deliv/profiel-$N/plugins/webeerlijk/instellingen.json" "$DIST/profiel-1/plugins/webeerlijk/instellingen.json" <<'PY'
import json, sys
live = json.load(open(sys.argv[1], encoding="utf-8")); new = json.load(open(sys.argv[2], encoding="utf-8"))
if live.get("filter") is not False: sys.exit("live instellingen: filter is not false (509 not in this bundle)")
add = [k for k in ("webzoek", "kind", "blok_termen") if k in new]
if set(add) != {"webzoek", "kind", "blok_termen"} or new["webzoek"] is not True: sys.exit("render has no open search keys: render with --webzoek profiel-1")
for k in add: live[k] = new[k]
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(live, ensure_ascii=False))
print("instellingen.json: keys added " + ",".join(add))
PY
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
echo "zoeken-bundle: webeerlijk/__init__.py sha256 $(shasum -a 256 "$F" | cut -c1-8) (render $(shasum -a 256 "$DIST/profiel-1/plugins/webeerlijk/__init__.py" | cut -c1-8) + 509 guard)"
ALLOW_BUNDLE_CHANGE="plugins/webeerlijk/__init__.py plugins/webeerlijk/instellingen.json" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
