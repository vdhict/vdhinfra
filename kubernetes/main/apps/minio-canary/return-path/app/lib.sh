# Shared by the steps. a = old MinIO, b = Silo, both in this pod, each on its own volume.
# pgsty/mc has bash and coreutils only (no grep, sed, awk, diff).
set -euo pipefail
shopt -s inherit_errexit
export MC_NO_COLOR=1 MC_CONFIG_DIR=/tmp/mc
STEP=${0##*/}
R=/work/result
say() { echo "$*"; echo "$*" >> "$R"; }
finish() { local rc=$?; [ $rc = 0 ] || say "RETURNPATH=FAIL step=$STEP rc=$rc"; tail -c 3800 "$R" > /dev/termination-log; }
trap finish EXIT
al() { local i; for i in $(seq 1 60); do if al_once 2>/dev/null; then return 0; fi; sleep 2; done; return 1; }
al_once() { mc alias set a http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc alias set b http://127.0.0.1:9100 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null; }
gen() { dd if=/dev/urandom of="$1" bs=1048576 count="$2" status=none; }

# "sha256  key" of every object in bucket $2 of alias $1, sorted. A read or list error stops the step.
sums() { local d; d=$(mktemp -d /work/s.XXXXXX); mc cp --quiet --recursive "$1/$2/" "$d/" >/dev/null; ( cd "$d"; shopt -s globstar nullglob dotglob; for f in **/*; do [ ! -f "$f" ] || sha256sum "$f"; done ) | LC_ALL=C sort; rm -rf "$d"; }
# Content check of runbook step 5: keys whose content differs or that exist on one side only, one per line.
differ() { sums "$1" "$3" > /tmp/l1; sums "$2" "$3" > /tmp/l2; [ -s /tmp/l1 ]; LC_ALL=C comm -3 /tmp/l1 /tmp/l2 | tr -d '\t' | cut -c67- | LC_ALL=C sort -u; }

# An application that keeps writing to $1 while a copy runs: new keys, same-size overwrites of existing keys (plain and
# SSE-S3) and deletes. /work/ledger/<bucket>/<key> holds what was last acknowledged ("gone" after a delete).
writer() {
  local s=$1 tag=$2 i=0 k
  put() { mc cp --quiet /tmp/w "$s/$1/$2" >/dev/null && sha256sum /tmp/w | cut -c1-64 > "/work/ledger/$1/$2" && date +%s%3N >> /work/acks; }
  while [ ! -e /work/stop ]; do
    i=$((i+1))
    head -c 4096 /dev/urandom > /tmp/w; put plain "$tag$i"
    gen /tmp/w 1; put plain "s$((i % 8 + 1))"
    gen /tmp/w 1; put enc "e$((i % 4 + 1))"
    if [ $((i % 4)) = 0 ]; then k=$tag$((i-2)); mc rm --quiet "$s/plain/$k" >/dev/null && echo gone > "/work/ledger/plain/$k"; fi
  done
}
start_writer() { mkdir -p /work/ledger/plain /work/ledger/enc; rm -f /work/stop; : > /work/acks; writer "$1" "$2" & WRITER=$!; sleep 3; }
stop_writer() { touch /work/stop; wait "$WRITER"; }

# Copy $1 to $2 while the writer runs on $1, then stop the writer (in production: the fence), then the last pass.
# The runbook allows no --remove while the writer runs. Errors of those passes are normal (a key can go away mid-copy);
# the last pass must be clean. At least two passes and 30 seconds.
copy_live() {
  local from=$1 to=$2 tag=$3 x n rc t0 t1 during=0 clean=0 ok m bad stale=0 k
  start_writer "$from" "$tag"
  t0=$(date +%s%3N)
  n=0
  while [ $n -lt 2 ] || [ $(($(date +%s%3N) - t0)) -lt 30000 ]; do n=$((n+1)); ok=1; for x in plain enc restic; do rc=0; mc mirror --quiet --preserve --overwrite "$from/$x" "$to/$x" >/dev/null 2>&1 || rc=$?; [ $rc = 0 ] || ok=0; echo "live pass $n $x rc=$rc"; done; clean=$((clean+ok)); done
  t1=$(date +%s%3N)
  kill -0 "$WRITER"
  stop_writer
  while read -r m; do if [ "$m" -ge "$t0" ] && [ "$m" -le "$t1" ]; then during=$((during+1)); fi; done < /work/acks
  say "$tag writes acknowledged during the copy=$during copy-ms=$((t1-t0))"
  say "$tag copy rounds while writing=$n without any error=$clean"
  [ "$during" -ge 20 ]
  for x in plain enc restic; do mc mirror --quiet --preserve --overwrite --remove "$from/$x" "$to/$x" >/dev/null; done
  # Runbook step 5: what the last pass missed is copied by key and checked again.
  for x in plain enc restic; do
    bad=$(differ "$from" "$to" $x)
    for k in $bad; do stale=$((stale+1)); mc cp --quiet "$from/$x/$k" "$to/$x/$k" >/dev/null; done
    bad=$(differ "$from" "$to" $x)
    [ -z "$bad" ] || { say "$tag $x DIFFERENT"; return 1; }
    say "$tag $x equal n=$(wc -l < /tmp/l2)"
  done
  say "$tag missed by the last mirror pass, found by the content check=$stale"
  ledger "$to" "$tag"
}
# Every acknowledged write (and delete) is on the target.
ledger() {
  local x f want n=0 lost
  for x in plain enc; do
    sums "$1" $x > /tmp/have; cut -c67- /tmp/have | LC_ALL=C sort > /tmp/keys
    : > /tmp/kept; : > /tmp/gone
    for f in /work/ledger/$x/*; do n=$((n+1)); want=$(<"$f"); if [ "$want" = gone ]; then echo "${f##*/}" >> /tmp/gone; else echo "$want  ${f##*/}" >> /tmp/kept; fi; done
    LC_ALL=C sort -o /tmp/kept /tmp/kept; LC_ALL=C sort -o /tmp/gone /tmp/gone
    lost=$(LC_ALL=C comm -23 /tmp/kept /tmp/have; LC_ALL=C comm -12 /tmp/gone /tmp/keys)
    [ -z "$lost" ] || { say "$2 LOST an acknowledged write or delete in $x"; return 1; }
  done
  say "$2 acknowledged keys checked=$n lost=0"
}
