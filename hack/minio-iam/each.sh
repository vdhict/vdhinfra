#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# Run the existing per-identity checks for every identity of a set
# (inc-2026-09-20-002, docs/design/minio-per-app-users-20261216.md).
#
#   each.sh restic   IDS="PFX|own-target ..."             -> restic-check.sh
#   each.sh verify   IDS="PFX|rw|own|f1,f2 PFX|ro|b1,b2|f1,f2 ..."
#                                                         -> iam-verify.sh (rw)
#                                                         -> iam-verify-ro.sh (ro)
#
# Every identity runs in its own subshell that exports ONLY that identity's
# key pair under the names the child script expects. Refuses if root is
# visible. Secrets are never printed (the child scripts redact their output).
# bash builtins + coreutils only (runs in the mc and the volsync image).
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
MODE="${1:?usage: each.sh restic|verify}"
[ -n "${IDS:-}" ] || { echo "FATAL: IDS empty"; exit 2; }
if [ -n "${MINIO_ROOT_USER:-}${MINIO_ROOT_PASSWORD:-}" ]; then
  echo "FATAL: root credentials visible - the checks would prove nothing"; exit 2
fi
SCRIPT_DIR="${SCRIPT_DIR:-/iam}"
FAILS=0; N=0
for spec in $IDS; do
  IFS='|' read -r P a b c <<<"$spec"
  ak_var="${P}_ACCESS_KEY"; sk_var="${P}_SECRET_KEY"
  [ -n "${!ak_var:-}" ] && [ -n "${!sk_var:-}" ] || { echo "FAIL[$P] $ak_var/$sk_var empty"; FAILS=$((FAILS+1)); continue; }
  N=$((N+1))
  echo "════ $MODE $P ════"
  case "$MODE" in
    restic)
      ( export AWS_ACCESS_KEY_ID="${!ak_var}" AWS_SECRET_ACCESS_KEY="${!sk_var}" RESTIC_BUCKET="$a"
        exec /bin/bash "$SCRIPT_DIR/restic-check.sh" ) || FAILS=$((FAILS+1)) ;;
    verify)
      own="$b"; IFS=',' read -r -a foreign <<<"$c"
      if [ "$a" = ro ]; then script="$SCRIPT_DIR/iam-verify-ro.sh"; else script="$SCRIPT_DIR/iam-verify.sh"; fi
      ( export S3_ACCESS_KEY="${!ak_var}" S3_SECRET_KEY="${!sk_var}" MC_CONFIG_DIR="/tmp/mc-verify-$P"
        exec /bin/bash "$script" "$own" "${foreign[@]}" ) || FAILS=$((FAILS+1)) ;;
    *) echo "FATAL: unknown mode $MODE"; exit 2 ;;
  esac
done
echo "EACH-VERDICT mode=$MODE identities=$N fail=$FAILS"
[ "$FAILS" -eq 0 ]
