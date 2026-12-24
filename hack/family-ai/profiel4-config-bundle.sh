#!/usr/bin/env bash
# Profiel 4 to Hermes v0.23.6 (tsk-2026-11-13-108, Argus route b 24-12): add two settings to config.yaml of the LIVE
# profiel-4 bundle and nothing else. No arguments. Run through the key route, after Argus has read it:
#   mise exec -C ~/Code/homelab-migration/vdhinfra -- bash <absolute path to this script>
# The repo it builds in is the one this script lives in, not the caller's directory (mise changes it).
# Both settings already live: nothing is built. Output is names, counts, checksums and yes/no only. No commit, no push.
set +x
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/lib.sh"
[ $# -eq 0 ] || die "no arguments: profiel 4 only"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"; cd "$ROOT"
LIVE="$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-4/bundle.sops.yaml"; [ -f "$LIVE" ] || die "no live bundle for profiel-4"
umask 077
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
D="$TMP/deliv/profiel-4"; mkdir -p "$D"
sops -d --output-type json "$LIVE" 2>/dev/null | python3 -I -c '
import sys, json, base64, io, tarfile
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(json.load(sys.stdin)["data"]["bundle.tar.gz"])))
t.extractall(sys.argv[1], filter="data")' "$D" 2>/dev/null || die "cannot read the live bundle"
rm -f "$D/SHA256SUMS"
rc=0; python3 -I "$HERE/profiel4_config_patch.py" "$D/config.yaml" || rc=$?
case "$rc" in
  0) ;;
  3) echo "gebouwd: nee (beide staan al live)"; exit 0 ;;
  *) die "config.yaml not patched, nothing built" ;;
esac
( cd "$TMP/deliv" && find . -type f | sed 's|^\./||' | LC_ALL=C sort | xargs shasum -a 256 > "$TMP/SHA256SUMS" ) && mv "$TMP/SHA256SUMS" "$TMP/deliv/SHA256SUMS"
unset VANGNET_AAN PIN_ONGELDIG_OK ALLOW_PLUGIN_CHANGE
ALLOW_BUNDLE_CHANGE="config.yaml" bash "$HERE/build-bundle.sh" 4 "$TMP/deliv"
echo "gebouwd: ja"
