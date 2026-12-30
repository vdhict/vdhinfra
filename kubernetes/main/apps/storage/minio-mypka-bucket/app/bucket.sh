#!/usr/bin/env bash
# Idempotent: bucket mypka-volsync exists, versioning is enabled, noncurrent versions expire after 14 days (never the
# current version). Root comes from the Job env (existing minio-secret), never as an argument. Prints nothing; the
# result (states only) goes to the termination message.
set -u -o pipefail
exec >/dev/null 2>&1
RESULT_FILE="${RESULT_FILE:-/dev/termination-log}"
export MC_CONFIG_DIR="${MC_CONFIG_DIR:-/mc/config}" MC_NO_COLOR=1
BUCKET=mypka-volsync
DAYS=14
report=""
add() { report+="$1"$'\n'; printf '%s' "$report" >"$RESULT_FILE"; }
trap 'rm -rf "${MC_CONFIG_DIR:?}"' EXIT
export MC_HOST_local="http://${MINIO_ROOT_USER}:${MINIO_ROOT_PASSWORD}@minio.storage.svc.cluster.local:9000"
mc mb --ignore-existing "local/$BUCKET" || { add "FAIL step=mb"; exit 1; }
mc version enable "local/$BUCKET" || { add "FAIL step=version-enable"; exit 1; }
exact() { # the rule set holds NoncurrentVersionExpiration of exactly $DAYS days and no expiry of current versions
  local r
  r=$(mc ilm rule export "local/$BUCKET" 2>&1) || return 1
  [[ $r == *NoncurrentVersionExpiration* ]] || return 1
  [[ $r =~ \"NoncurrentDays\"[[:space:]]*:[[:space:]]*${DAYS}([^0-9]|$) ]] || return 1
  [[ $r =~ \"Days\"[[:space:]]*: ]] && return 1
  [[ $r =~ \"Date\"[[:space:]]*: ]] && return 1
  return 0
}
exact || mc ilm rule add --noncurrent-expire-days "$DAYS" --expire-delete-marker "local/$BUCKET" || { add "FAIL step=ilm-add"; exit 1; }
info=$(mc version info "local/$BUCKET" 2>&1)
v=$(printf '%s' "$info" | tr 'A-Z' 'a-z')
[[ $v == *enabled* && $v != *suspended* && $v != *unversioned* ]] && add "versioning=enabled" || { add "FAIL versioning"; exit 1; }
exact && add "noncurrent-expire-days=$DAYS" || { add "FAIL ilm=not-exact"; exit 1; }
add "RESULT=OK"
