#!/usr/bin/env bash
# Read-only check: versioning and object lock per bucket (tsk-2026-12-20-121, proof point 6).
# Design and conditions: Argus, 2026-12-22 (vault runs/argus/2026-12-22-minio-silo-bewijspunt6.md).
# Only reads: mc ls, mc version info, and one signed GET /<bucket>?object-lock. No mc admin, no debug, no set -x.
# Not "mc retention info": mc (RELEASE.2026-12-16) turns every error of that call into "does not support
# locking" and drops the S3 code, so "off" cannot be told from a denied or broken request.
# pgsty/mc has bash and coreutils only (no grep, sed, awk, jq, curl, openssl), hence bash SigV4 over /dev/tcp.
# Prints nothing. The result goes to $RESULT_FILE (the termination message): bucket names, states, counts.
# Fails closed: HTTP 404 with code ObjectLockConfigurationNotFoundError is the only error that counts as off;
# anything else or empty output is UNKNOWN (with HTTP status and code) and the exit code is 1.
set -u -o pipefail
exec >/dev/null 2>&1

RESULT_FILE="${RESULT_FILE:-/dev/termination-log}"
export MC_CONFIG_DIR="${MC_CONFIG_DIR:-/mc/config}"
export MC_NO_COLOR=1

report=""
add() { report+="$1"$'\n'; printf '%s' "$report" >"$RESULT_FILE"; }
cleanup() { rm -rf "${MC_CONFIG_DIR:?}"; }
trap cleanup EXIT
die() { add "UNKNOWN step=$1"; add "RESULT=UNKNOWN"; exit 1; }
squeeze() { printf '%s' "${1//[$' \t\r\n']/}"; }

# SigV4. Keys travel as hex through builtins and stdin only, never as an argument of another program.
tohex() { local h; h=$(od -An -v -tx1 | tr -d ' \n'); printf '%s' "$h"; }
esc() { local h=$1 o=""; while [ -n "$h" ]; do o+="\\x${h:0:2}"; h=${h:2}; done; printf '%s' "$o"; }
sha() { local d; d=$(sha256sum); printf '%s' "${d%% *}"; }
hmac() { # hmac <key-hex> <message>: HMAC-SHA256 as hex
  local k=$1 i b h ipad="" opad="" inner
  [ "${#k}" -le 128 ] || k=$(printf '%b' "$(esc "$k")" | sha)
  while [ "${#k}" -lt 128 ]; do k+=00; done
  for ((i = 0; i < 128; i += 2)); do
    b=$((16#${k:i:2}))
    printf -v h '\\x%02x' $((b ^ 0x36)); ipad+=$h
    printf -v h '\\x%02x' $((b ^ 0x5c)); opad+=$h
  done
  inner=$({ printf '%b' "$ipad"; printf '%s' "$2"; } | sha)
  { printf '%b' "$opad"; printf '%b' "$(esc "$inner")"; } | sha
}
sign() { # sign <bucket> <host> <amzdate>: the Authorization value for GET /<bucket>?object-lock
  local day=${3:0:8} region=us-east-1 empty key canon scope
  empty=$(printf '' | sha)
  canon="GET"$'\n'"/$1"$'\n'"object-lock="$'\n'"host:$2"$'\n'"x-amz-content-sha256:$empty"$'\n'"x-amz-date:$3"$'\n\n'
  canon+="host;x-amz-content-sha256;x-amz-date"$'\n'"$empty"
  scope="$day/$region/s3/aws4_request"
  key=$(printf 'AWS4%s' "$MINIO_ROOT_PASSWORD" | tohex)
  key=$(hmac "$key" "$day")
  key=$(hmac "$key" "$region")
  key=$(hmac "$key" s3)
  key=$(hmac "$key" aws4_request)
  key=$(hmac "$key" "AWS4-HMAC-SHA256"$'\n'"$3"$'\n'"$scope"$'\n'"$(printf '%s' "$canon" | sha)")
  printf 'AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=%s' \
    "$MINIO_ROOT_USER" "$scope" "$key"
}
get_object_lock() { # get_object_lock <bucket>: the raw HTTP response
  local hostport host port date auth empty
  [[ $MINIO_ENDPOINT =~ ^http://([a-z0-9.-]+):([0-9]+)$ ]] || return 1
  host=${BASH_REMATCH[1]} port=${BASH_REMATCH[2]} hostport="${BASH_REMATCH[1]}:${BASH_REMATCH[2]}"
  date=$(date -u +%Y%m%dT%H%M%SZ)
  auth=$(sign "$1" "$hostport" "$date")
  empty=$(printf '' | sha)
  exec 3<>"/dev/tcp/$host/$port" || return 1
  printf 'GET /%s?object-lock= HTTP/1.1\r\nHost: %s\r\nx-amz-content-sha256: %s\r\nx-amz-date: %s\r\nAuthorization: %s\r\nConnection: close\r\n\r\n' \
    "$1" "$hostport" "$empty" "$date" "$auth" >&3
  timeout 10 cat <&3
  local rc=$?
  exec 3<&- 3>&-
  return "$rc"
}
lock_state() { # lock_state <raw HTTP response>: off, on, on(MODE,N unit) or UNKNOWN(status,code)
  local resp status="" code="" mode="" n="" unit=""
  # Patterns in variables: an inline \< is a word boundary in GNU regex.
  local re_code='<Code>([A-Za-z0-9]+)</Code>' re_mode='<Mode>([A-Z]+)</Mode>' re_span='<(Days|Years)>([0-9]+)</'
  resp=$(squeeze "$1")
  [[ $1 =~ ^HTTP/1\.[01]\ ([0-9]{3}) ]] && status=${BASH_REMATCH[1]}
  [[ $resp =~ $re_code ]] && code=${BASH_REMATCH[1]}
  if [ "$status" = 404 ] && [ "$code" = ObjectLockConfigurationNotFoundError ]; then
    printf off
  elif [ "$status" = 200 ] && [[ $resp == *"<ObjectLockEnabled>Enabled</ObjectLockEnabled>"* ]]; then
    [[ $resp =~ $re_mode ]] && mode=${BASH_REMATCH[1]}
    [[ $resp =~ $re_span ]] && unit=${BASH_REMATCH[1]} n=${BASH_REMATCH[2]}
    if [ -n "$mode" ]; then printf 'on(%s,%s%s)' "$mode" "$n" "$unit"; else printf on; fi
  else
    printf 'UNKNOWN(%s,%s)' "${status:-none}" "${code:-none}"
  fi
}

[ -n "${MINIO_ENDPOINT:-}" ] && [ -n "${MINIO_ROOT_USER:-}" ] && [ -n "${MINIO_ROOT_PASSWORD:-}" ] || die env

# Credentials on stdin, never as an argument.
printf '%s\n%s\n' "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" | mc alias set s "$MINIO_ENDPOINT" || die alias

out=$(mc ls --json s 2>&1) || die list
rest=$(squeeze "$out")
[[ $rest == *'"status":"error"'* ]] && die list
buckets=()
while [[ $rest == *'"key":"'* ]]; do
  rest=${rest#*'"key":"'}
  name=${rest%%'"'*}
  name=${name%/}
  [[ $name =~ ^[a-z0-9][a-z0-9.-]+$ ]] || die bucket-name
  buckets+=("$name")
done
[ "${#buckets[@]}" -gt 0 ] || die empty-list
add "buckets=${#buckets[@]}"

unknown=0
for b in "${buckets[@]}"; do
  ver=UNKNOWN
  if out=$(mc version info --json "s/$b" 2>&1); then
    j=$(squeeze "$out")
    if [[ $j == *'"status":"success"'* ]]; then
      case $j in
        *'"versioning":{"status":"Enabled"'*) ver=on ;;
        *'"versioning":{"status":"Suspended"'*) ver=suspended ;;
        *'"versioning":{"status":""'*) ver=off ;;
      esac
    fi
  fi

  lock=$(lock_state "$(get_object_lock "$b" 2>/dev/null)")

  extra=""
  if [ "$ver" = suspended ]; then
    # Counts only; object names are never written anywhere.
    if counts=$(mc ls --versions --recursive --json "s/$b" 2>/dev/null | {
      entries=0 keys=0 markers=0 prev=
      while IFS= read -r line; do
        [[ $line =~ \"status\":\ ?\"error\" ]] && exit 1
        [[ $line =~ \"isDeleteMarker\":\ ?true ]] && markers=$((markers + 1))
        if [[ $line =~ \"key\":\ ?\"(([^\"\\]|\\.)*)\" ]]; then
          entries=$((entries + 1))
          [ "${BASH_REMATCH[1]}" = "$prev" ] || keys=$((keys + 1))
          prev=${BASH_REMATCH[1]}
        fi
      done
      printf 'noncurrent=%s deletemarkers=%s' "$((entries - keys))" "$markers"
    }); then
      extra=" $counts"
    else
      extra=" counts=UNKNOWN"
      unknown=1
    fi
  fi

  if [ "$ver" = UNKNOWN ] || [[ $lock == UNKNOWN* ]]; then unknown=1; fi
  add "$b versioning=$ver objectlock=$lock$extra"
done

if [ "$unknown" = 1 ]; then add "RESULT=UNKNOWN"; exit 1; fi
add "RESULT=OK"
