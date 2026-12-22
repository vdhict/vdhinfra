set -euo pipefail
export HOME=/tmp AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD"
STEP=${0##*/}
say() { echo "$*"; echo "$*" >> /work/result; }
finish() { local rc=$?; [ $rc = 0 ] || say "RETURNPATH=FAIL step=$STEP rc=$rc"; tail -c 3800 /work/result > /dev/termination-log; }
trap finish EXIT
