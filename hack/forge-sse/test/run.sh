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
else echo "SKIP  shellcheck unavailable"; fi
for f in "$H"/*.sh; do bash -n "$f" || bad "bash -n $f"; done; ok "bash -n on all scripts"
python3 -I -X pycache_prefix="$W/cache" -m py_compile "$H/atrest.py" "$H/cfgbaseline.py" && ok "py_compile" || bad "py_compile"
if ! command -v yq >/dev/null; then
  for c in "$HOME"/.local/share/mise/installs/aqua-mikefarah-yq/*/yq; do
    if [ -x "$c" ]; then export PATH="$(dirname "$c"):$PATH"; break; fi
  done
fi
yq '.' "$H/canary.yaml" >/dev/null && yq '.' "$H/30-bucket-encrypt-job.yaml" >/dev/null && ok "yaml parses (canary, bucket job)" || bad "yaml parse"
if grep -n -E '—|–| -- ' "$H/README.md" >/dev/null 2>&1; then bad "em/en dash or spaced double hyphen in README prose"; else ok "README has no em-dash/double-hyphen prose"; fi

# 2 manifests
if command -v kubeconform >/dev/null && [ -d "${KUBE_SCHEMA_DIR:-}" ]; then
  r=$(kubeconform -schema-location "$KUBE_SCHEMA_DIR/{{.ResourceKind}}.json" -strict -ignore-missing-schemas -summary "$H/canary.yaml" "$H/30-bucket-encrypt-job.yaml" \
    "$REPO"/kubernetes/main/apps/security/external-secrets/stores/kms/*.yaml "$REPO"/kubernetes/main/apps/storage/minio/app/kms-externalsecret.yaml 2>&1 | tail -1)
  case "$r" in *"Invalid: 0, Errors: 0"*) ok "kubeconform strict: $r";; *) bad "kubeconform: $r";; esac
fi
if command -v kustomize >/dev/null; then
  kustomize build "$REPO/kubernetes/main/apps/devtools/forge-pg/app" >/dev/null && ok "kustomize forge-pg" || bad "kustomize forge-pg"
  kustomize build "$REPO/kubernetes/main/apps/security/external-secrets/stores/kms" >/dev/null && ok "kustomize build stores/kms" || bad "kustomize stores/kms"
  kustomize build "$REPO/kubernetes/main/apps/storage/minio/app" >/dev/null && ok "kustomize build storage/minio/app" || bad "kustomize minio app"
fi

PG="$REPO/kubernetes/main/apps/devtools/forge-pg/app"
export FAKE_CLUSTER="$W/cluster.json" FAKE_STORE="$W/store.json" FAKE_BACKUP="$W/backup.yaml"
yq -o=json 'select(.kind == "Cluster")' "$PG/cluster.yaml" > "$FAKE_CLUSTER"
yq -o=json '.' "$PG/objectstore.yaml" > "$FAKE_STORE"
jq -e '(.spec.backup | has("barmanObjectStore") | not) and
  any(.spec.plugins[]; .name == "barman-cloud.cloudnative-pg.io" and
      .parameters.barmanObjectName == "forge-pg" and .parameters.serverName == "forge-pg-enc1")' "$FAKE_CLUSTER" >/dev/null || bad "legacy backup layout or incorrect plugin"
jq -e '.kind == "ObjectStore" and .metadata.name == "forge-pg" and .spec.retentionPolicy == "120d" and
  .spec.configuration.wal.encryption == "AES256" and .spec.configuration.data.encryption == "AES256"' "$FAKE_STORE" >/dev/null || bad "ObjectStore encryption or retention"
yq -o=json 'select(.kind == "ScheduledBackup")' "$PG/cluster.yaml" |
  jq -e '.spec.method == "plugin" and .spec.pluginConfiguration.name == "barman-cloud.cloudnative-pg.io"' >/dev/null || bad "scheduled plugin backup"
python3 -I "$REPO/hack/ci/test_cnpg_status_readers.py" || bad "CNPG status readers"

# 3 preflight against the fake kubectl
export KUBECTL="$T/fake-kubectl" IAM_RUN=/usr/bin/false
PY=$(command -v python3); export PY
IMG='docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e238f95c277084ff4ea3d1767cda5cd53739d1405d86f5bb6cfa5022d8f'
yq -o=json 'select(.kind == "Deployment")' "$H/canary.yaml" | jq -se --arg img "$IMG" '
  map({name: .metadata.name, c: .spec.template.spec.containers[0]}) |
  length == 2 and all(.[]; .c.image == $img and .c.args[0] == "silo") and
  any(.[]; .name == "minio-kms" and any(.c.env[]; .name == "MINIO_KMS_SECRET_KEY_FILE" and .value == "/kms/MINIO_KMS_SECRET_KEY")) and
  any(.[]; .name == "minio-nokms" and all(.c.env[]; .name | startswith("MINIO_KMS") | not))' >/dev/null || bad "Silo canary pair"
KEYFILE="$W/key"; python3 -I -c 'import base64,os;print("forge-kms:" + base64.b64encode(os.urandom(32)).decode(), end="")' > "$KEYFILE"
export FAKE_IMG="$IMG"; FAKE_SECRET_B64=$(base64 < "$KEYFILE" | tr -d '\n'); export FAKE_SECRET_B64
EXP=$(sha256sum < "$KEYFILE" | cut -c1-8)
SNAP="$W/snap.txt"; echo "DSM snapshot GMT+01 2026-12-21 10:00 share /volume1/minio" > "$SNAP"; export SNAPSHOT_EVIDENCE="$SNAP"
export EXPECT_KEY_SHA8=$EXP
out=$("$H/00-preflight.sh" restart 2>&1); rc=$?
if [ $rc = 0 ]; then ok "preflight restart: all PASS on a healthy fake"; else bad "preflight restart rc=$rc"; echo "$out"; fi
if grep -q -F -f "$KEYFILE" <<<"$out"; then bad "preflight printed the key"; else ok "preflight never prints the key"; fi
"$H/00-preflight.sh" key >/dev/null 2>&1 && ok "preflight key: sha8 matches expected" || bad "preflight key with right sha8"
EXPECT_KEY_SHA8=deadbeef "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted a wrong sha8" || ok "preflight key: wrong sha8 refused"
for m in key restart chain; do
  env -u EXPECT_KEY_SHA8 "$H/00-preflight.sh" $m >/dev/null 2>&1 && bad "preflight $m passed without an offline sha8 (finding 2)" || ok "preflight $m: refuses without EXPECT_KEY_SHA8/KEY_SHA8_FILE"
done
env -u EXPECT_KEY_SHA8 KEY_SHA8_FILE="$W/sha8" "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted a missing KEY_SHA8_FILE" || ok "preflight key: unreadable KEY_SHA8_FILE is not a comparison"
echo "$EXP" > "$W/sha8"; env -u EXPECT_KEY_SHA8 KEY_SHA8_FILE="$W/sha8" "$H/00-preflight.sh" key >/dev/null 2>&1 && ok "preflight key: KEY_SHA8_FILE alone satisfies the comparison" || bad "KEY_SHA8_FILE"
FAKE_CPOLICY=Owner "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted creationPolicy Owner (finding 1)" || ok "preflight refuses creationPolicy Owner"
FAKE_OWNER=ExternalSecret "$H/00-preflight.sh" key >/dev/null 2>&1 && bad "preflight accepted an ownerReference on the Secret" || ok "preflight refuses an ownerReference on the key Secret"
grep -q 'creationPolicy: Orphan' "$REPO/kubernetes/main/apps/storage/minio/app/kms-externalsecret.yaml" && ok "manifest: creationPolicy Orphan" || bad "manifest creationPolicy is not Orphan (finding 1)"
grep -q 'refreshPolicy: CreatedOnce' "$REPO/kubernetes/main/apps/storage/minio/app/kms-externalsecret.yaml" && ! grep -q 'refreshInterval' "$REPO/kubernetes/main/apps/storage/minio/app/kms-externalsecret.yaml" && ok "manifest: refreshPolicy CreatedOnce, no refreshInterval" || bad "manifest refresh (finding 6)"
grep -q 'no$' /dev/null; grep -q 'gives the key no' "$REPO/kubernetes/main/apps/security/external-secrets/stores/kms/externalsecret.yaml" && bad "token item text still claims no extra reader (finding 7)" || ok "token item text no longer claims 'no extra reader'"
env -u SNAPSHOT_EVIDENCE "$H/00-preflight.sh" restart >/dev/null 2>&1 && bad "restart passed without snapshot evidence (finding 5)" || ok "preflight restart: refuses without SNAPSHOT_EVIDENCE"
echo "snapshot of something else" > "$W/snap2.txt"; SNAPSHOT_EVIDENCE="$W/snap2.txt" "$H/00-preflight.sh" restart >/dev/null 2>&1 && bad "restart accepted evidence not naming /volume1/minio" || ok "preflight restart: evidence must name /volume1/minio"
touch -t 202612010000 "$W/snap3.txt"; echo "/volume1/minio" > "$W/snap3.txt"; touch -t 202612010000 "$W/snap3.txt"; SNAPSHOT_EVIDENCE="$W/snap3.txt" "$H/00-preflight.sh" restart >/dev/null 2>&1 && bad "restart accepted old snapshot evidence" || ok "preflight restart: old snapshot evidence refused"
"$H/00-preflight.sh" chain >/dev/null 2>&1 && ok "preflight chain: healthy fake passes (pod env, fresh syncs)" || bad "preflight chain healthy"
FAKE_POD_ENV='OTHER\n' "$H/00-preflight.sh" chain >/dev/null 2>&1 && bad "chain passed with a pod without the key file (finding 4)" || ok "preflight chain: refuses a running pod without MINIO_KMS_SECRET_KEY_FILE"
FAKE_SYNC=2026-12-21T09:00:00Z "$H/00-preflight.sh" chain >/dev/null 2>&1 && bad "chain passed with stale lastSyncTime (finding 5)" || ok "preflight chain: refuses ReplicationSources not synced after the restart"
FAKE_SYNC='' "$H/00-preflight.sh" chain >/dev/null 2>&1 && bad "chain passed with empty lastSyncTime" || ok "preflight chain: refuses ReplicationSources without lastSyncTime"
FAKE_CHAIN_PHASE=running "$H/30-bucket-encrypt.sh" >/dev/null 2>&1 && bad "bucket default set before the encrypted chain (finding 4)" || ok "30-bucket-encrypt: refuses before the first encrypted base backup"
out=$(FAKE_CHAIN_PHASE='' "$H/35-iam-rewrite.sh" "$W/ev" 2>&1); case "$out" in *"encrypted chain does not exist"*) true;; *) false;; esac && ok "35-iam-rewrite: refuses without the encrypted chain" || bad "35-iam-rewrite chain precondition (finding 8)"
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
  { head -c 32 /dev/zero; if [ "$3" = 1 ]; then printf '\037\213data'; else head -c 64 /dev/urandom | LC_ALL=C tr -d '\037'; fi; } > "$FAKE_DATA/$1/uuid1/part.1"
}
B=forge-backups/forge-pg
mkobj $B/forge-pg/base/20260923T105001/data.tar.gz 0 1; mkobj $B/forge-pg/wals/0000000100000001/000000010000000100000001.gz 0 1
mkobj $B/forge-pg-enc1/base/20261221T100000/data.tar.gz 1 0; mkobj $B/forge-pg-enc1/wals/0000000100000001/000000010000000100000009.gz 1 0
mkdir -p "$FAKE_DATA/.minio.sys/config/iam/users/forge-pg/identity.json" "$FAKE_DATA/.minio.sys/config/iam/users/ha-twin-seed-w/identity.json"
printf 'sealedblob' > "$FAKE_DATA/.minio.sys/config/iam/users/forge-pg/identity.json/xl.meta"
printf 'secretKey plain' > "$FAKE_DATA/.minio.sys/config/iam/users/ha-twin-seed-w/identity.json/xl.meta"
for field in serverName barmanObjectName wal data; do
  case "$field" in
    wal|data) jq "del(.spec.configuration.$field.encryption)" "$FAKE_STORE" > "$W/broken"
              export_var=FAKE_STORE ;;
    *) jq "del(.spec.plugins[].parameters.$field)" "$FAKE_CLUSTER" > "$W/broken"
       export_var=FAKE_CLUSTER ;;
  esac
  env "$export_var=$W/broken" "$H/40-chain.sh" >/dev/null 2>&1
  [ $? = 1 ] && [ ! -e "$FAKE_BACKUP" ] && ok "no backup without $field" || bad "missing $field"
done
"$H/40-chain.sh" && yq -e '.kind == "Backup" and .spec.cluster.name == "forge-pg" and .spec.method == "plugin" and .spec.pluginConfiguration.name == "barman-cloud.cloudnative-pg.io"' "$FAKE_BACKUP" >/dev/null && ok "on-demand plugin Backup" || bad "plugin chain"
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


# 7 finding 8: a failing at-rest proof in 35-iam-rewrite must fail the script (needs the data section above)
printf '#!/bin/sh\nexit 0\n' > "$W/iam-run-ok"; chmod +x "$W/iam-run-ok"
rm -rf "$FAKE_DATA/forge-backups/forge-pg/forge-pg-enc1"
IAM_RUN="$W/iam-run-ok" "$H/35-iam-rewrite.sh" "$W/ev1" >/dev/null 2>&1 && bad "35-iam-rewrite ignored a failing at-rest proof (finding 8)" || ok "35-iam-rewrite: failing at-rest proof gives a non-zero exit"

# 8 finding 3: Sander's script refuses an existing path, reads the file back (also age) and compares
: > "$W/exists.key"; before=$(wc -c < "$FAKE_OP_DIR/argv.log")
"$H/sander-kms-key.sh" --offline "$W/exists.key" >/dev/null 2>&1; r=$?
[ $r = 3 ] && [ ! -s "$W/exists.key" ] && [ "$(wc -c < "$FAKE_OP_DIR/argv.log")" = "$before" ] && ok "sander: an existing offline path is refused before anything is created" || bad "sander overwrote or proceeded on an existing path (rc=$r)"
printf '#!/bin/sh\nif [ "$1" = -d ]; then echo wrong-key | tr -d "\\n"; else cat >/dev/null; echo junk; fi\n' > "$W/bad-age"; chmod +x "$W/bad-age"
out=$(AGEBIN="$W/bad-age" "$H/sander-kms-key.sh" --offline "$W/a.key" --age-recipient age1x --age-identity "$W/id" 2>&1); r=$?
[ $r = 1 ] && case "$out" in *DIFFERENT*) true;; *) false;; esac && ok "sander: a copy that does not decrypt to the key gives DIFFERENT (exit 1)" || bad "sander accepted a bad age copy (rc=$r)"
out=$("$H/sander-kms-key.sh" --offline "$W/b.key" --age-recipient age1x 2>&1); r=$?
[ $r = 2 ] && ok "sander: --age-recipient without --age-identity is refused" || bad "sander age without identity (rc=$r)"
AGEB=$(ls "$HOME"/.local/share/mise/installs/aqua-filo-sottile-age/latest/age* 2>/dev/null | head -1)
if [ -n "$AGEB" ] && [ -x "$(dirname "$AGEB")/age-keygen" ]; then
  "$(dirname "$AGEB")/age-keygen" -o "$W/id.txt" >/dev/null 2>&1; rcp=$(grep -o 'age1[a-z0-9]*' "$W/id.txt" | head -1)
  out=$(AGEBIN="$AGEB" "$H/sander-kms-key.sh" --offline "$W/c.key" --age-recipient "$rcp" --age-identity "$W/id.txt" 2>&1); r=$?
  [ $r = 0 ] && case "$out" in *MATCH*) true;; *) false;; esac && ok "sander: real age copy is decrypted and MATCHes" || bad "sander real age round trip (rc=$r)"
else ok "sander: real age not installed, round trip skipped"; fi

echo "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]
