#!/usr/bin/env bash
# G1 row a, step P: READ-ONLY preflight before any MinIO restart. Changes nothing. Exit 0 = all PASS.
#   00-preflight.sh key        key plumbing only (ExternalSecret synced, Secret shape ok, hash printed): before commit 2
#   00-preflight.sh restart    everything needed right before the MinIO restart (commit 2)
#   00-preflight.sh chain      AFTER the MinIO restart, before commit 3 (the encrypted chain): the running MinIO pod has the key
#                              file, and every ReplicationSource synced after the pod started
# HARD conditions (Argus findings 2 and 5): in modes key, restart and chain the sha8 of the key must be compared with
# Sander's offline copy: EXPECT_KEY_SHA8=xxxxxxxx (what his script printed) or KEY_SHA8_FILE=<file with the sha8>; without
# either the script FAILS. Mode restart also needs SNAPSHOT_EVIDENCE=<file> (see below).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"
MODE=${1:-restart}
refuse_frozen

if [ "$MODE" != key ]; then
  img=$(k -n "$NS_MINIO" get deploy minio -o jsonpath='{.spec.template.spec.containers[0].image}')
  [ "$img" = "$PINNED_MINIO_REF" ] && pass "Silo image matches the SSE canary (digest e4c99e23)" || fail "MinIO image differs from the pinned ref: $img"
  rd=$(k -n "$NS_MINIO" get deploy minio -o jsonpath='{.status.readyReplicas}')
  [ "$rd" = 1 ] && pass "MinIO 1/1 ready" || fail "MinIO readyReplicas=$rd"
fi

es=$(k -n "$NS_MINIO" get externalsecret minio-kms -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)
[ "$es" = True ] && pass "ExternalSecret storage/minio-kms Ready" || fail "ExternalSecret storage/minio-kms not Ready (status='$es')"
pol=$(k -n "$NS_MINIO" get externalsecret minio-kms -o jsonpath='{.spec.target.deletionPolicy}' 2>/dev/null)
[ "$pol" = Retain ] && pass "minio-kms deletionPolicy Retain (Argus C5)" || fail "minio-kms deletionPolicy='$pol', want Retain"
cpol=$(k -n "$NS_MINIO" get externalsecret minio-kms -o jsonpath='{.spec.target.creationPolicy}' 2>/dev/null)
[ "$cpol" = Orphan ] && pass "minio-kms creationPolicy Orphan (a revert cannot garbage-collect the key Secret)" || fail "minio-kms creationPolicy='$cpol', want Orphan"
own=$(k -n "$NS_MINIO" get secret minio-kms -o jsonpath='{.metadata.ownerReferences[*].kind}' 2>/dev/null)
[ -z "$own" ] && pass "Secret minio-kms has no ownerReference" || fail "Secret minio-kms has ownerReference ($own): a revert would delete it"
shape=$(secret_key_shape)
[ "$shape" = OK ] && pass "Secret minio-kms holds <name>:<base64 32 bytes>" || fail "Secret minio-kms missing or wrong shape ($shape)"
have=$(secret_key_sha8)
say "INFO  key sha8 in cluster = $have (compare with Sander's script output)"
if [ -z "${EXPECT_KEY_SHA8:-}" ] && [ ! -r "${KEY_SHA8_FILE:-/nonexistent}" ]; then
  fail "no offline-copy sha8 given (set EXPECT_KEY_SHA8 or KEY_SHA8_FILE): the key cannot be compared with Sander's offline copy"
fi
if [ -n "${EXPECT_KEY_SHA8:-}" ]; then
  [ "$have" = "$EXPECT_KEY_SHA8" ] && pass "key sha8 equals the one Sander recorded" || fail "key sha8 $have != expected $EXPECT_KEY_SHA8"
fi
if [ -r "${KEY_SHA8_FILE:-/nonexistent}" ]; then
  rec=$(cut -c1-8 "$KEY_SHA8_FILE")
  [ "$have" = "$rec" ] && pass "key sha8 equals the recorded one ($KEY_SHA8_FILE)" || fail "key sha8 changed since it was recorded (STOP: a changed key makes every SSE object unreadable)"
fi
if [ "$MODE" = chain ]; then
  # the RUNNING pod (not only the Deployment) must carry the key file env: commit 3 may only follow a restart that happened
  penv=$(k -n "$NS_MINIO" get pods -l app.kubernetes.io/name=minio -o jsonpath='{range .items[*].spec.containers[0].env[*]}{.name}{"\n"}{end}')
  printf '%s\n' "$penv" | grep -qx MINIO_KMS_SECRET_KEY_FILE && pass "running MinIO pod has MINIO_KMS_SECRET_KEY_FILE" || fail "running MinIO pod has no MINIO_KMS_SECRET_KEY_FILE (commit 2 not rolled out: do NOT merge commit 3)"
  start=$(k -n "$NS_MINIO" get pods -l app.kubernetes.io/name=minio -o jsonpath='{.items[0].status.startTime}')
  stale=0; n=0
  for t in $(k get replicationsource -A -o jsonpath='{range .items[*]}{.status.lastSyncTime}{"|"}{end}' | tr '|' ' ') ; do n=$((n + 1)); [[ "$t" < "$start" ]] && stale=$((stale + 1)); done
  tot=$(k get replicationsource -A --no-headers | wc -l | tr -d ' ')
  [ -n "$start" ] && [ "$tot" -gt 0 ] && [ "$n" = "$tot" ] && [ "$stale" = 0 ] && pass "all $tot ReplicationSources have a lastSyncTime after the MinIO restart ($start)" || fail "ReplicationSources: $n of $tot have a lastSyncTime, $stale older than the restart ($start); wait for the next hourly sync"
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
if [ "$MODE" = restart ]; then
  # Hard condition (Argus finding 5): proof of a Synology snapshot of /volume1/minio taken in the last 6 hours. DSM is not
  # reachable from here, so the operator saves the snapshot name and time in a file that names the share.
  if [ -s "${SNAPSHOT_EVIDENCE:-/nonexistent}" ] && grep -q 'volume1/minio' "$SNAPSHOT_EVIDENCE" && [ -n "$(find "$SNAPSHOT_EVIDENCE" -mmin -360 2>/dev/null)" ]; then
    pass "snapshot evidence of /volume1/minio present and younger than 6 hours ($SNAPSHOT_EVIDENCE)"
  else fail "no snapshot evidence: set SNAPSHOT_EVIDENCE=<file naming /volume1/minio, written within 6 hours, with the DSM snapshot name and time>"; fi
fi
ksr=$(k -n flux-system get kustomization minio -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')
[ "$ksr" = True ] && pass "Flux Kustomization minio Ready" || fail "Flux Kustomization minio not Ready"
say "RESULT: $FAILS failure(s)"
[ "$FAILS" = 0 ]
