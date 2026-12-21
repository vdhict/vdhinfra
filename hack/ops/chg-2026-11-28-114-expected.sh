#!/usr/bin/env bash
# chg-2026-11-28-114: derive the check's expected values from the SOPS bundles in git (tsk-2026-12-20-991).
# Runs on the host that holds the age key (the Mini). Decrypts in a private temp dir (mode 700, removed by trap),
# writes ONLY hashes and toolset names to hack/ops/chg-2026-11-28-114-expected.env, prints counts and an exit code.
# Never prints, cats or keeps decrypted content. Usage: chg-2026-11-28-114-expected.sh   (from anywhere in the repo)
set -euo pipefail
umask 077
ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$ROOT/age.key}"
PATH="/opt/homebrew/bin:$PATH"
[ -f "$SOPS_AGE_KEY_FILE" ] || { echo "no age key on this host" >&2; exit 3; }
command -v sops >/dev/null || { echo "sops missing" >&2; exit 3; }
[ -z "$(git -C "$ROOT" status --porcelain -- kubernetes/main/apps/family-ai)" ] || { echo "family-ai bundles are dirty in git, refused" >&2; exit 4; }
TMP="$(mktemp -d)"; chmod 700 "$TMP"
trap 'rm -rf "$TMP"' EXIT
OUT="$ROOT/hack/ops/chg-2026-11-28-114-expected.env"
for p in test test-kind 2 3; do
  mkdir "$TMP/$p"
  sops -d --output-type json "$ROOT/kubernetes/main/apps/family-ai/hermes/profiel-$p/bundle.sops.yaml" > "$TMP/$p.json"
  python3 -I - "$TMP/$p.json" "$TMP/$p" <<'PY'
import sys, json, base64, io, tarfile
d = json.load(open(sys.argv[1]))["data"]["bundle.tar.gz"]
t = tarfile.open(fileobj=io.BytesIO(base64.b64decode(d)))
t.extractall(sys.argv[2], filter="data")
PY
  rm -f "$TMP/$p.json"
done
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
ts() { python3 -I -c '
import sys
L=open(sys.argv[1]).read().splitlines(); i=L.index("  api_server:"); out=[]
for l in L[i+1:]:
    if not l.startswith("    - "): break
    out.append(l.strip()[2:].strip("\""))
print(",".join(out))' "$1"; }
{
  echo "# derived from the SOPS bundles in git by chg-2026-11-28-114-expected.sh; hashes and toolset names only"
  echo "GIT_HEAD=$(git -C "$ROOT" rev-parse --short=12 HEAD)"
  echo "SOUL_TEST=$(sha "$TMP/test/SOUL.md")"
  echo "SOUL_TEST_KIND=$(sha "$TMP/test-kind/SOUL.md")"
  echo "CLOUD_SOUL_TEST_KIND=$(sha "$TMP/test-kind/plugins/model-providers/family-cloud/cloud-SOUL.md")"
  echo "LESSTOF_2=$(sha "$TMP/2/plugins/lesstof/__init__.py")"
  echo "LESSTOF_3=$(sha "$TMP/3/plugins/lesstof/__init__.py")"
  echo "LESSTOF_TEST_KIND=$(sha "$TMP/test-kind/plugins/lesstof/__init__.py")"
  echo "CLOUD_2=$(sha "$TMP/2/plugins/model-providers/family-cloud/__init__.py")"
  echo "CLOUD_3=$(sha "$TMP/3/plugins/model-providers/family-cloud/__init__.py")"
  echo "TOOLSETS_TEST=$(ts "$TMP/test/config.yaml")"
  echo "TOOLSETS_TEST_KIND=$(ts "$TMP/test-kind/config.yaml")"
} > "$OUT.new"
[ "$(grep -c '=.' "$OUT.new")" = "$(grep -c '=' "$OUT.new")" ] || { echo "an expected value is empty, refused" >&2; rm -f "$OUT.new"; exit 5; }
chmod 600 "$OUT.new"; mv "$OUT.new" "$OUT"
echo "expected.env: $(grep -c '=' "$OUT") values, files $(find "$TMP" -type f | wc -l), exit 0"
