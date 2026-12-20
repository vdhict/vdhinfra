#!/usr/bin/env bash
# G1 row a, step P: READ-ONLY preflight before any MinIO restart. Changes nothing. Exit 0 = all PASS.
#   00-preflight.sh key        key plumbing only (ExternalSecret synced, Secret shape ok, hash printed): before commit 2
#   00-preflight.sh restart    everything needed right before the MinIO restart (commit 2)
#   00-preflight.sh chain      before the forge-pg encrypted chain (commit 3): MinIO already runs with the key
# Expected sha8 of the key (the one Sander's script printed) can be given as EXPECT_KEY_SHA8=xxxxxxxx.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"
MODE=${1:-restart}
refuse_frozen

if [ "$MODE" != key ]; then
  img=$(k -n "$NS_MINIO" get deploy minio -o jsonpath='{.spec.template.spec.containers[0].image}')
  [ "$img" = "$PINNED_MINIO_REF" ] && pass "MinIO image is the pinned ref (digest 1ca1b68b)" || fail "MinIO image differs from the pinned ref: $img"
  rd=$(k -n "$NS_MINIO" get deploy minio -o jsonpath='{.status.readyReplicas}')
  [ "$rd" = 1 ] && pass "MinIO 1/1 ready" || fail "MinIO readyReplicas=$rd"
fi

es=$(k -n "$NS_MINIO" get externalsecret minio-kms -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)
[ "$es" = True ] && pass "ExternalSecret storage/minio-kms Ready" || fail "ExternalSecret storage/minio-kms not Ready (status='$es')"
pol=$(k -n "$NS_MINIO" get externalsecret minio-kms -o jsonpath='{.spec.target.deletionPolicy}' 2>/dev/null)
[ "$pol" = Retain ] && pass "minio-kms deletionPolicy Retain (Argus C5)" || fail "minio-kms deletionPolicy='$pol', want Retain"
shape=$(secret_key_shape)
[ "$shape" = OK ] && pass "Secret minio-kms holds <name>:<base64 32 bytes>" || fail "Secret minio-kms missing or wrong shape ($shape)"
have=$(secret_key_sha8)
say "INFO  key sha8 in cluster = $have (compare with Sander's script output)"
if [ -n "${EXPECT_KEY_SHA8:-}" ]; then
  [ "$have" = "$EXPECT_KEY_SHA8" ] && pass "key sha8 equals the one Sander recorded" || fail "key sha8 $have != expected $EXPECT_KEY_SHA8"
fi
if [ -r "${KEY_SHA8_FILE:-/nonexistent}" ]; then
  rec=$(cut -c1-8 "$KEY_SHA8_FILE")
  [ "$have" = "$rec" ] && pass "key sha8 equals the recorded one ($KEY_SHA8_FILE)" || fail "key sha8 changed since it was recorded (STOP: a changed key makes every SSE object unreadable)"
fi
[ "$MODE" = key ] && { say "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]; exit; }

# --- users and traffic around the restart ---
bk=$(k -n devtools get backups.postgresql.cnpg.io -o jsonpath='{range .items[*]}{.status.phase}{"\n"}{end}' | grep -c -v -E '^(completed|failed)$')
[ "$bk" = 0 ] && pass "no CNPG Backup is running (devtools)" || fail "$bk CNPG Backup(s) in progress in devtools"
for c in "devtools forge-pg" "database postgres16"; do
  set -- $c
  rdy=$(k -n "$1" get cluster.postgresql.cnpg.io "$2" -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}')
  [ "$rdy" = True ] && pass "$2 ContinuousArchiving=True" || fail "$2 ContinuousArchiving=$rdy"
done
mv=$(k get pods -A -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.phase}{"\n"}{end}' | grep -c -E '^volsync-(src|dst)-.* Running$')
[ "$mv" = 0 ] && pass "no VolSync mover is running now" || fail "$mv VolSync mover pod(s) Running now (wait for a quiet minute; movers retry, but do not restart under them)"
mr=$(k -n "$NS_MINIO" get jobs -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.active}{"\n"}{end}' | grep -c -E '^minio-offsite-mirror.* [1-9]')
[ "$mr" = 0 ] && pass "off-site mirror job not running" || fail "off-site mirror job running"
nrs=$(k get replicationsource -A --no-headers | wc -l | tr -d ' ')
say "INFO  ReplicationSources: $nrs (VolSync retries a failed sync at its next schedule)"
ksr=$(k -n flux-system get kustomization minio -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')
[ "$ksr" = True ] && pass "Flux Kustomization minio Ready" || fail "Flux Kustomization minio not Ready"
say "RESULT: $FAILS failure(s)"
[ "$FAILS" = 0 ]
