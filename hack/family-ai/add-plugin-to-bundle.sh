#!/usr/bin/env bash
# Add (or update) one plugin from this repo in a live profile's SOPS config bundle (tsk-2026-12-20-991).
#   hack/family-ai/add-plugin-to-bundle.sh <1|2|3|4|test|test-kind> <plugin-name>   (plugin source: hack/family-ai/plugins/<name>/)
#
# Reads the LIVE bundle from Git (sops -d), puts plugins/<name>/ (no tests, no caches) next to it, makes sure <name> is in
# config.yaml plugins.enabled, writes a delivery-shaped tree with a root SHA256SUMS and runs build-bundle.sh on it, so
# every guard there stays: the change guard names exactly config.yaml and plugins/<name>/*, the allow-list, the size cap,
# the SHA256SUMS check. Nothing else in the bundle changes (SOUL.md and every other plugin stay byte for byte).
# Prints counts and checksums only; the decrypted tree lives in a mode-700 temp dir that is removed on exit.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
N="${1:-}"; P="${2:-}"
case "$N" in 1|2|3|4|test|test-kind) ;; *) die "usage: $0 <1|2|3|4|test|test-kind> <plugin-name>";; esac
case "$P" in ""|*[!a-z0-9_-]*) die "plugin name must be [a-z0-9_-]+";; esac
ROOT="$(git rev-parse --show-toplevel)"
SRC="$ROOT/hack/family-ai/plugins/$P"; [ -f "$SRC/__init__.py" ] && [ -f "$SRC/plugin.yaml" ] || die "no plugin source at $SRC"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$N/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-$N"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/deliv/profiel-$N" "$TMP/live"
sops -d --output-type json "$LIVE" | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$TMP/live" || die "cannot read the live bundle"
cp -R "$TMP/live/." "$TMP/deliv/profiel-$N/"; rm -f "$TMP/deliv/profiel-$N/SHA256SUMS"
D="$TMP/deliv/profiel-$N"
rm -rf "$D/plugins/$P"; mkdir -p "$D/plugins/$P"
( cd "$SRC" && find . -type f ! -name 'test_*' ! -name '*.pyc' ! -path '*/__pycache__/*' | sed 's|^\./||' ) | while IFS= read -r f; do
  mkdir -p "$D/plugins/$P/$(dirname "$f")"; cp "$SRC/$f" "$D/plugins/$P/$f"; done
python3 -I - "$D/config.yaml" "$P" <<'PY'
import re, sys
p, name = sys.argv[1], sys.argv[2]
lines = open(p, encoding="utf-8").read().split("\n")
try:
    i = lines.index("plugins:")
except ValueError:
    sys.exit("config.yaml has no top-level plugins: block")
j = i + 1
if lines[j].strip() != "enabled:":
    sys.exit("plugins: block has no enabled: list first")
j += 1; last = j - 1
while j < len(lines) and re.match(r'^\s+- ', lines[j]):
    if lines[j].strip() == f'- "{name}"':
        print("config.yaml: already enabled"); sys.exit(0)
    last = j; j += 1
lines.insert(last + 1, f'    - "{name}"')
open(p, "w", encoding="utf-8").write("\n".join(lines))
print("config.yaml: plugin enabled")
PY
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
files=$(cd "$D" && find plugins/$P -type f | LC_ALL=C sort | tr '\n' ' ')
ALLOW_BUNDLE_CHANGE="config.yaml $(for f in $files; do printf '%s ' "$f"; done)" "$ROOT/hack/family-ai/build-bundle.sh" "$N" "$TMP/deliv"
