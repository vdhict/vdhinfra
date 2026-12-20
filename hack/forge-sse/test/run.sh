#!/usr/bin/env bash
# Offline tests for hack/forge-sse: shellcheck, syntax, manifests (kubeconform, kustomize) and behaviour of the scripts
# against FAKE kubectl/op (no cluster, no 1Password). Exit 0 = all pass.
set -uo pipefail
T=$(cd "$(dirname "$0")" && pwd); H=$(dirname "$T"); REPO=$(cd "$H/../.." && pwd)
FAILS=0; ok() { echo "ok    $*"; }; bad() { echo "FAIL  $*"; FAILS=$((FAILS + 1)); }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
export FORGE_SSE_ANY_TIME=yes

# 1 static
SC=""
for c in shellcheck "$HOME"/.local/share/mise/installs/aqua-koalaman-shellcheck/*/shellcheck-*/shellcheck; do
  "$c" --version >/dev/null 2>&1 && { SC=$c; break; }
done
if [ -n "$SC" ]; then
  "$SC" -S warning -x "$H"/*.sh "$T/run.sh" "$T/fake-kubectl" "$T/fake-op" && ok "shellcheck (warning level) on all scripts" || bad "shellcheck"
else bad "shellcheck not available"; fi
for f in "$H"/*.sh; do bash -n "$f" || bad "bash -n $f"; done; ok "bash -n on all scripts"
python3 -I -m py_compile "$H/atrest.py" "$H/cfgbaseline.py" && ok "py_compile" || bad "py_compile"
yq '.' "$H/canary.yaml" >/dev/null && yq '.' "$H/30-bucket-encrypt-job.yaml" >/dev/null && ok "yaml parses (canary, bucket job)" || bad "yaml parse"
if grep -n -E '—|–| -- ' "$H/README.md" >/dev/null 2>&1; then bad "em/en dash or spaced double hyphen in README prose"; else ok "README has no em-dash/double-hyphen prose"; fi

# 2 manifests
if command -v kubeconform >/dev/null; then
  r=$(kubeconform -strict -ignore-missing-schemas -summary "$H/canary.yaml" "$H/30-bucket-encrypt-job.yaml" \
    "$REPO"/kubernetes/main/apps/security/external-secrets/stores/kms/*.yaml "$REPO"/kubernetes/main/apps/storage/minio/app/kms-externalsecret.yaml 2>&1 | tail -1)
  case "$r" in *"Invalid: 0, Errors: 0"*) ok "kubeconform strict: $r";; *) bad "kubeconform: $r";; esac
fi
if command -v kustomize >/dev/null; then
  kustomize build "$REPO/kubernetes/main/apps/security/external-secrets/stores/kms" >/dev/null && ok "kustomize build stores/kms" || bad "kustomize stores/kms"
  kustomize build "$REPO/kubernetes/main/apps/storage/minio/app" >/dev/null && ok "kustomize build storage/minio/app" || bad "kustomize minio app"
fi

# 3 preflight against the fake kubectl
export KUBECTL="$T/fake-kubectl"
IMG='quay.io/minio/minio:RELEASE.2024-09-09T16-59-28Z@sha256:1ca1b68b0d8bff8eda22e11eafb9243d65b143e4c3e3f63bcf412c5df8464125'
KEYFILE="$W/key"; python3 -I -c 'import base64,os;print("forge-kms:" + base64.b64encode(os.urandom(32)).decode(), end="")' > "$KEYFILE"
export FAKE_IMG="$IMG"; FAKE_SECRET_B64=$(base64 < "$KEYFILE" | tr -d '\n'); export FAKE_SECRET_B64
EXP=$(sha256sum < "$KEYFILE" | cut -c1-8)
out=$("$H/00-preflight.sh" restart 2>&1); rc=$?
if [ $rc = 0 ]; then ok "preflight restart: all PASS on a healthy fake"; else bad "preflight restart rc=$rc"; echo "$out"; fi
if grep -q -F -f "$KEYFILE" <<<"$out"; then bad "preflight printed the key"; else ok "preflight never prints the key"; fi
EXPECT_KEY_SHA8=$EXP "$H/00-preflight.sh" key >/dev/null 2>&1 && ok "preflight key: sha8 matches expected" || bad "preflight key with right sha8"
EXPECT_KEY_SHA8=deadbeef "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted a wrong sha8" || ok "preflight key: wrong sha8 refused"
FAKE_SECRET_B64=$(printf 'forge-kms:AAAA' | base64) "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted a short key" || ok "preflight refuses a key that is not 32 bytes"
FAKE_POLICY=Delete "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted deletionPolicy Delete" || ok "preflight refuses deletionPolicy other than Retain"
FAKE_IMG=other:tag "$H/00-preflight.sh" restart >/dev/null 2>&1 && bad "preflight accepted another MinIO image" || ok "preflight refuses a MinIO image that is not the pinned ref"
FAKE_PODS='volsync-src-x Running\n' "$H/00-preflight.sh" restart >/dev/null 2>&1 && bad "preflight ignored a running VolSync mover" || ok "preflight refuses while a VolSync mover runs"
FORGE_SSE_ANY_TIME=no "$H/00-preflight.sh" key >/dev/null 2>&1; r=$?
h=$(TZ=Europe/Amsterdam date +%H)
if [ "$((10#$h))" -ge 8 ] && [ "$((10#$h))" -lt 23 ]; then ok "window guard: inside the window now, outside case not testable at this hour (rc=$r)"
elif [ $r = 3 ]; then ok "window guard stops outside 08:00-22:59"; else bad "window guard"; fi

# 4 at-rest proof against a fake volume
export FAKE_DATA="$W/data"; mkdir -p "$FAKE_DATA"
mkobj() { # dir sealed(0/1) gzip-at-32(0/1)
  mkdir -p "$FAKE_DATA/$1/uuid1"
  if [ "$2" = 1 ]; then printf 'xxX-Minio-Internal-Server-Side-Encryption-S3-Sealed-Keyxx' > "$FAKE_DATA/$1/xl.meta"; else printf 'plain-meta' > "$FAKE_DATA/$1/xl.meta"; fi
  { head -c 32 /dev/zero; if [ "$3" = 1 ]; then printf '\037\213data'; else head -c 64 /dev/urandom | tr -d '\037'; fi; } > "$FAKE_DATA/$1/uuid1/part.1"
}
B=forge-backups/forge-pg
mkobj $B/forge-pg/base/20260923T105001/data.tar.gz 0 1; mkobj $B/forge-pg/wals/0000000100000001/000000010000000100000001.gz 0 1
mkobj $B/forge-pg-enc1/base/20261221T100000/data.tar.gz 1 0; mkobj $B/forge-pg-enc1/wals/0000000100000001/000000010000000100000009.gz 1 0
mkdir -p "$FAKE_DATA/.minio.sys/config/iam/users/forge-pg/identity.json" "$FAKE_DATA/.minio.sys/config/iam/users/ha-twin-seed-w/identity.json"
printf 'sealedblob' > "$FAKE_DATA/.minio.sys/config/iam/users/forge-pg/identity.json/xl.meta"
printf 'secretKey plain' > "$FAKE_DATA/.minio.sys/config/iam/users/ha-twin-seed-w/identity.json/xl.meta"
out=$(python3 -I "$H/atrest.py" --prefix $B/forge-pg-enc1 --control $B/forge-pg --iam 2>&1); rc=$?
if [ $rc = 0 ]; then ok "atrest: sealed enc1 chain PASS with a valid plaintext control"; else bad "atrest PASS case rc=$rc"; echo "$out"; fi
case "$out" in *"still with plaintext secretKey: 1"*) ok "atrest --iam counts the one plaintext identity file";; *) bad "atrest iam count: $out";; esac
mkobj $B/forge-pg-enc1/wals/0000000100000001/000000010000000100000010.gz 0 1
python3 -I "$H/atrest.py" --prefix $B/forge-pg-enc1 --control $B/forge-pg >/dev/null 2>&1; [ $? = 1 ] && ok "atrest: one unsealed/readable object makes it FAIL" || bad "atrest FAIL case"
python3 -I "$H/atrest.py" --prefix $B/forge-pg-enc1 --control $B/forge-pg-enc1 >/dev/null 2>&1; [ $? = 2 ] && ok "atrest: an encrypted control is rejected (cannot prove anything)" || bad "atrest invalid control"

# 5 config baseline
BL="$W/base.txt"
python3 -I "$H/cfgbaseline.py" before "$BL" >/dev/null && python3 -I "$H/cfgbaseline.py" after "$BL" >/dev/null && ok "cfgbaseline: unchanged config compares identical" || bad "cfgbaseline identical"
printf 'changed' > "$FAKE_DATA/.minio.sys/config/iam/users/forge-pg/identity.json/xl.meta"
python3 -I "$H/cfgbaseline.py" after "$BL" >/dev/null 2>&1; [ $? = 1 ] && ok "cfgbaseline: a rewritten IAM file is detected" || bad "cfgbaseline change"
python3 -I "$H/cfgbaseline.py" before "$BL" >/dev/null 2>&1 && bad "cfgbaseline overwrote a baseline" || ok "cfgbaseline: write-once"

# 6 Sander's script against the fake op: the key travels in stdin only
export FAKE_OP_DIR="$W/op"; mkdir -p "$FAKE_OP_DIR"; export OP="$T/fake-op"
"$H/sander-kms-key.sh" --dry-run >/dev/null && [ ! -e "$FAKE_OP_DIR/argv.log" ] && ok "sander --dry-run calls nothing" || bad "sander dry-run"
out=$("$H/sander-kms-key.sh" --offline "$W/offline.key" 2>&1); rc=$?
if [ $rc = 0 ]; then ok "sander script runs to the end against the fake op"; else bad "sander rc=$rc"; echo "$out" | sed 's/forge-kms:[A-Za-z0-9+\/=]*/<redacted>/'; fi
python3 -I - "$FAKE_OP_DIR" "$W/offline.key" <<'PY' && ok "sander: 1P item holds forge-kms:<32 random bytes b64>, offline copy equals it" || bad "sander key shape/offline equality"
import base64, glob, json, sys
k = None
for f in sorted(glob.glob(sys.argv[1] + "/item.*.json")):
    for fl in json.load(open(f))["fields"]:
        if fl.get("label") == "MINIO_KMS_SECRET_KEY":
            k = fl["value"]
off = open(sys.argv[2]).read()
n, b = k.split(":", 1)
assert n == "forge-kms" and len(base64.b64decode(b, validate=True)) == 32 and off == k
PY
if grep -q 'forge-kms:' "$FAKE_OP_DIR/argv.log"; then bad "key found in op argv"; else ok "sander: key never in any op argv"; fi
if grep -q 'TOKEN-PLACEHOLDER' "$FAKE_OP_DIR/argv.log"; then bad "token found in op argv"; else ok "sander: token never in any op argv"; fi
case "$out" in *forge-kms:*) bad "sander printed the key";; *) ok "sander: key never printed";; esac
case "$out" in *TOKEN-PLACEHOLDER*) bad "sander printed the token";; *) ok "sander: token never printed";; esac
case "$out" in *MATCH*) ok "sander: hash MATCH line printed";; *) bad "sander MATCH line";; esac
"$H/sander-kms-key.sh" --verify-offline "$W/offline.key" 2>&1 | grep -q '^MATCH' && ok "sander --verify-offline reports MATCH" || bad "verify-offline"
printf 'tampered' > "$W/offline.key"; "$H/sander-kms-key.sh" --verify-offline "$W/offline.key" >/dev/null 2>&1 && bad "verify-offline accepted a different file" || ok "sander --verify-offline detects a different offline copy"

echo "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]
