#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Prove a READ-ONLY MinIO identity (the offsite mirror) can read what rclone
# needs and can write/delete nothing (inc-2026-09-20-002).
#
# usage: iam-verify-ro.sh <own-bucket[,own-bucket...]> <foreign-bucket>...
# env:   S3_ACCESS_KEY, S3_SECRET_KEY, MINIO_ENDPOINT (optional)
#
# Positive (each own bucket): list. On volsync: stat + get the esphome restic
#   `config` object to /dev/null (encrypted, never printed) - what rclone
#   --checksum does (HEAD + GET).
# Negative (each own bucket): put of a new key, delete of the canary object
#   _iam-verify/ro-delete-canary (CANARY_BUCKETS in iam-apply.sh). Put: 403 on the
#   PUT itself. Delete: mc says Access Denied and the canary survives. A broken policy can only remove the canary; an
#   unexpected put is removed and reported FAIL. No canary = no DELETE = FAIL.
# Negative (each foreign bucket, admin API, mb): 403.
# Denial asserted at the HTTP layer, same method as iam-verify.sh.
# bash builtins + coreutils + mc only.
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
[ $# -ge 1 ] || { echo "usage: $0 <own-bucket[,..]> <foreign-bucket>..."; exit 2; }
IFS=',' read -r -a OWN <<<"$1"; shift
MINIO_ENDPOINT="${MINIO_ENDPOINT:-http://minio.storage.svc.cluster.local:9000}"
export MC_CONFIG_DIR="${MC_CONFIG_DIR:-/tmp/mc-verify-ro}"
export MC_NO_COLOR=1
A=scoped
TS=$(date -u +%Y%m%dT%H%M%SZ)
PASS=0; FAILN=0
if [ -n "${MINIO_ROOT_USER:-}${MINIO_ROOT_PASSWORD:-}" ]; then
  echo "FATAL: root credentials visible in this environment - the test would prove nothing"; exit 2
fi
[ -n "${S3_ACCESS_KEY:-}" ] && [ -n "${S3_SECRET_KEY:-}" ] || { echo "FATAL: S3_ACCESS_KEY/S3_SECRET_KEY empty"; exit 2; }
ROOT_MC_DIR="${ROOT_MC_DIR:-/tmp/mc-apply}"
if [ -e "$ROOT_MC_DIR" ]; then echo "FATAL: root-isolation: $ROOT_MC_DIR is VISIBLE to this container"; exit 2; fi
redact() { local s="$1"; s="${s//"${S3_SECRET_KEY}"/<redacted>}"; printf '%s' "$s"; }
mkdir -p "$MC_CONFIG_DIR"
mc alias set "$A" "$MINIO_ENDPOINT" "$S3_ACCESS_KEY" "$S3_SECRET_KEY" >/dev/null 2>&1 || { echo "FATAL: alias set"; exit 2; }
echo "identity=$S3_ACCESS_KEY own=[${OWN[*]}] foreign=[$*] ts=$TS"
OUT=""; RC=0; HTTP=""; WHTTP=""; ERRLINE=""
call() { RC=0; OUT=$(mc --json "$@" 2>&1) || RC=$?; }
ok()  { PASS=$((PASS+1)); echo "PASS[$1] $2"; }
bad() { FAILN=$((FAILN+1)); echo "FAIL[$1] $2"; }
call_http() {
  RC=0; HTTP=""; WHTTP=""; ERRLINE=""
  local out line method=""
  out=$(mc --debug "$@" 2>&1) || RC=$?
  while IFS= read -r line; do
    case "$line" in
      *"<DEBUG> "[A-Z]*" /"*" HTTP/1.1"*) method="${line#*<DEBUG> }"; method="${method%% *}";;
      *"<DEBUG> HTTP/1.1 "[0-9][0-9][0-9]*)
        line="${line#*HTTP/1.1 }"; line="${line%% *}"; HTTP="$HTTP${HTTP:+,}$line"
        case "$method" in PUT|POST|DELETE) WHTTP="$WHTTP${WHTTP:+,}$line";; esac;;
      "mc: <ERROR>"*) ERRLINE="$line";;
    esac
  done <<<"$out"
}
expect_denied() {
  local id="$1" d="$2"; shift 2
  call_http "$@"
  echo "RAW[$id] rc=$RC http=[$HTTP] $(redact "$ERRLINE")"
  # Leading 2xx = the bucket-level GetBucketLocation that the policy allows and mc sends
  # first on an own bucket (as in iam-verify.sh). Any 2xx after that, or no 403, fails.
  local H=",$HTTP,"
  while case "$H" in ,2[0-9][0-9],*) true;; *) false;; esac; do H=",${H#,*,}"; done
  case "$H" in
    *,2[0-9][0-9],*) bad "$id" "$d -> a 2xx response was returned (http=[$HTTP])";;
    *,403,*) ok "$id" "$d -> 403 AccessDenied";;
    *) bad "$id" "$d -> no 403 seen (http=[$HTTP])";;
  esac
}
# mc deletes an existing key with a bulk DeleteObjects, which answers 200 and names the
# refusal in the body: PASS = mc reports Access Denied AND the canary is still there.
expect_rm_denied() {
  local id="$1" d="$2" t="$3" still=0
  call_http rm --force "$t"
  local rrc=$RC err="$ERRLINE"
  call stat "$t"; still=$RC
  echo "RAW[$id] rc=$rrc stat-after=$still $(redact "$err")"
  case "$rrc:$still:$err" in
    0:*) bad "$id" "$d -> the delete succeeded";;
    *:0:*"Access Denied"*) ok "$id" "$d -> AccessDenied, canary still there";;
    *) bad "$id" "$d -> not proven (rm rc=$rrc, stat rc=$still)";;
  esac
}
# Writes to an own bucket: mc also reads it (allowed, so 200s before AND after the
# refusal), so only the answers to PUT/POST/DELETE requests count.
expect_write_denied() {
  local id="$1" d="$2"; shift 2
  call_http "$@"
  echo "RAW[$id] rc=$RC http=[$HTTP] write=[$WHTTP] $(redact "$ERRLINE")"
  case ",$WHTTP," in
    *,2[0-9][0-9],*) bad "$id" "$d -> the write request got a 2xx";;
    *,403,*) ok "$id" "$d -> 403 AccessDenied";;
    *) bad "$id" "$d -> no write request answered 403 (write=[$WHTTP])";;
  esac
}
WORK=$(mktemp -d)
printf 'iam-verify-ro %s\n' "$TS" > "$WORK/small"
for b in "${OWN[@]}"; do
  call ls "$A/$b/"; echo "RAW[P-$b-list] rc=$RC"
  [ $RC -eq 0 ] && ok "P-$b-list" "list $b" || bad "P-$b-list" "list $b rc=$RC"
  expect_write_denied "N-$b-put" "put into own bucket $b" cp "$WORK/small" "$A/$b/_iam-verify-ro-$TS"
  case ",$WHTTP," in *,2[0-9][0-9],*) call rm --force "$A/$b/_iam-verify-ro-$TS"; echo "RAW[N-$b-put-cleanup] rc=$RC";; esac
  # The canary is written by iam-apply (root): a plain rm only sends a DELETE for a key
  # that exists, and a working delete right then removes nothing but the canary.
  expect_rm_denied "N-$b-rm" "delete the canary in own bucket $b" "$A/$b/_iam-verify/ro-delete-canary"
done
call stat "$A/volsync/esphome/config"; echo "RAW[P-stat] rc=$RC"
[ $RC -eq 0 ] && ok "P-stat" "stat volsync/esphome/config" || bad "P-stat" "stat rc=$RC"
call cat "$A/volsync/esphome/config"
if [ $RC -eq 0 ] && [ -n "$OUT" ]; then ok "P-get" "get volsync/esphome/config (${#OUT} bytes, not printed)"; else bad "P-get" "get rc=$RC"; fi
OUT=""
for b in "$@"; do
  expect_denied "N-$b-list" "list $b"            ls "$A/$b/"
  expect_denied "N-$b-get"  "stat/get key in $b" stat "$A/$b/_iam-verify-absent-$TS"
done
# VERSIONED=1 (Argus B2, after design step 10): no history or bucket config.
if [ "${VERSIONED:-0}" = 1 ]; then
  for b in "${OWN[@]}"; do
    expect_denied "V-$b-listversions" "ListBucketVersions on $b"     ls --versions "$A/$b/esphome/"
    expect_denied "V-$b-versioning"   "PutBucketVersioning on $b"   version suspend "$A/$b"
    expect_denied "V-$b-ilm"          "PutBucketLifecycle on $b"    ilm rule add --expire-days 1 "$A/$b"
    expect_denied "V-$b-policy"       "PutBucketPolicy on $b"       anonymous set download "$A/$b/_iam-verify-ro/"
  done
fi
expect_denied "N-admin-info"  "mc admin info"      admin info "$A"
expect_denied "N-admin-users" "mc admin user list" admin user list "$A"
MB="iam-verify-must-not-exist-$(date +%s)"
expect_denied "N-mb" "create a new bucket" mb "$A/$MB"
case ",$HTTP," in *,2[0-9][0-9],*) call rb "$A/$MB"; echo "RAW[N-mb-cleanup] rc=$RC";; esac
rm -rf "$WORK" "$MC_CONFIG_DIR"
echo "VERDICT identity=$S3_ACCESS_KEY pass=$PASS fail=$FAILN"
[ $FAILN -eq 0 ]
