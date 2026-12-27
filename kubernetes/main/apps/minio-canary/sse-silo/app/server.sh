set -eu
exec >/dev/null 2>&1
export HOME=/tmp MINIO_UPDATE=off
MINIO_ROOT_USER=$(< /keys/root/user)
MINIO_ROOT_PASSWORD=$(< /keys/root/password)
export MINIO_ROOT_USER MINIO_ROOT_PASSWORD
exec silo server /data --address "127.0.0.1:$1" --console-address "127.0.0.1:$(($1 + 1))"
