#!/usr/bin/env bash
# Run on the Mini with OP_SERVICE_ACCOUNT_TOKEN. create adds missing items only.
# stage copies only the MinIO pairs to storage for run.sh. Always unstage afterwards.
set -euo pipefail
dir=${0%/*}
[[ $dir != "$0" ]] || dir=.
case "${1:-}" in
  create|stage) exec /usr/bin/python3 -I "$dir/keysets.py" "$1" ;;
  unstage) unset OP_SERVICE_ACCOUNT_TOKEN; kubectl -n storage delete secret minio-iam-keys-volsync-mypka --ignore-not-found ;;
  *) echo "usage: $0 create|stage|unstage" >&2; exit 1 ;;
esac
