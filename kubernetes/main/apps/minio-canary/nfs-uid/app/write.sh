set -euo pipefail
export HOME=/tmp MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
step=fs
trap 'rc=$?; set +e; [ $rc = 0 ] || { echo "NFSUID=FAIL step=$step rc=$rc"; id; ls -ldn /data; grep " /data " /proc/mounts; tail -c 350 /work/err /work/silo.log; } 2>&1 | head -c 1200 > /dev/termination-log' EXIT
exec 2>/work/err
: > /data/probe-1032; rm /data/probe-1032
step=connect
i=0; until mc alias set a http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1; do i=$((i+1)); [ $i -lt 90 ]; sleep 2; done
step=buckets
mc mb a/plain a/enc >/dev/null
mc encrypt set sse-s3 a/enc >/dev/null
mkdir -p /work/src; cd /work/src
head -c 104857600 /dev/urandom > big
for n in 1 2 3 4 5 6 7 8 9; do head -c $((n * 65536)) /dev/urandom > s$n; done
sha256sum big s? > /work/sums
step=copy
for b in plain enc; do mc cp --quiet big s? a/$b/ >/dev/null; done
step=stop
: > /work/kill-9000
i=0; until [ -e /work/stopped-9000 ]; do i=$((i+1)); [ $i -lt 90 ]; sleep 1; done
: > /work/start-9100
echo "written 20 objects (10 SSE-S3), server 1 stopped" > /dev/termination-log
