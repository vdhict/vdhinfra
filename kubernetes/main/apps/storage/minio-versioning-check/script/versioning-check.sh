#!/usr/bin/env bash
# Read-only check: versioning and object lock per bucket (tsk-2026-12-20-121, proof point 6).
# Design and conditions: Argus, 2026-12-22 (vault runs/argus/2026-12-22-minio-silo-bewijspunt6.md).
# Only reads: mc ls, mc version info, mc retention info --default. No mc admin, no debug, no set -x.
# pgsty/mc has bash and coreutils only (no grep, sed, awk, jq).
# Prints nothing. The result goes to $RESULT_FILE (the termination message): bucket names, states, counts.
# Fails closed: "no object lock configuration" is the only error that counts as off; anything else or
# empty output is UNKNOWN and the exit code is 1.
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

  lock=UNKNOWN
  if out=$(mc retention info --default --json "s/$b" 2>&1); then
    j=$(squeeze "$out")
    if [[ $j == *'"status":"success"'* && $j == *'"enabled":"Enabled"'* ]]; then
      lock=on
      mode=${j#*'"mode":"'}
      mode=${mode%%'"'*}
      validity=${j#*'"validity":"'}
      validity=${validity%%'"'*}
      [ -n "$mode" ] && lock="on($mode,$validity)"
    fi
  else
    j=$(squeeze "$out")
    [[ $j == *ObjectLockConfigurationNotFoundError* ]] && lock=off
  fi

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

  if [ "$ver" = UNKNOWN ] || [ "$lock" = UNKNOWN ]; then unknown=1; fi
  add "$b versioning=$ver objectlock=$lock$extra"
done

if [ "$unknown" = 1 ]; then add "RESULT=UNKNOWN"; exit 1; fi
add "RESULT=OK"
