set -euo pipefail
export HOME=/tmp MC_CONFIG_DIR=/tmp/mc MC_NO_COLOR=1
step=connect
trap 'rc=$?; [ $rc = 0 ] || echo "NFSUID=FAIL step=$step rc=$rc" > /dev/termination-log' EXIT
i=0; until mc alias set b http://127.0.0.1:9100 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1; do i=$((i+1)); [ $i -lt 90 ]; sleep 2; done
step=read
for b in plain enc; do
  mkdir -p /work/back-$b; mc cp --quiet --recursive b/$b/ /work/back-$b/ >/dev/null
  (cd /work/back-$b && sha256sum -c --quiet /work/sums)
done
step=list
n=$(mc ls b/plain | wc -l); m=$(mc ls b/enc | wc -l); [ "$n" -eq 10 ]; [ "$m" -eq 10 ]
step=owner
owner=$(ls -ldn /data/plain | { read -r _ _ u g _; echo "$u:$g"; })
[ "${owner%%:*}" = 1032 ]
step=delete
for b in plain enc; do mc rm --recursive --force --quiet b/$b/ >/dev/null; [ "$(mc ls b/$b | wc -l)" -eq 0 ]; mc rb b/$b >/dev/null; done
step=empty-share
: > /work/kill-9100
i=0; until [ -e /work/stopped-9100 ]; do i=$((i+1)); [ $i -lt 90 ]; sleep 1; done
rm -rf /data/.minio.sys
shopt -s nullglob dotglob
left=(); for e in /data/*; do case "${e##*/}" in @eaDir|"#recycle") ;; *) left+=("${e##*/}");; esac; done
[ "${#left[@]}" -eq 0 ]
v=PASS; case "$(< /work/control)" in OPEN*) v=PARTIAL;; esac
echo "NFSUID=$v owner=$owner read 20 of 20 equal (10 SSE-S3) after restart, list 10+10, deleted, share left empty, $(< /work/found) entries from earlier runs reused, $(< /work/control)" > /dev/termination-log
