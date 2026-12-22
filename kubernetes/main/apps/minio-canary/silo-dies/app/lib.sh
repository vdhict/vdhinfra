# Shared by the steps. a = old MinIO (:9000), b = Silo in charge (:9100, gets killed), c = fresh Silo on a copy (:9200).
set -euo pipefail
shopt -s inherit_errexit
export HOME=/tmp MC_NO_COLOR=1 MC_CONFIG_DIR=/tmp/mc AWS_DEFAULT_REGION=us-east-1
export AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD"
STEP=${0##*/}
CTL=/work/ctl
A=http://127.0.0.1:9000 B=http://127.0.0.1:9100 C=http://127.0.0.1:9200
MINE=
say() { echo "$*"; echo "$*" >> /work/result; MINE+="$*"$'\n'; }
# Kubernetes shares 12 KiB of messages over the 19 containers (646 bytes each) and cuts off the end: each step leaves
# its own lines only, the result (DRILL=...) first, never more than 600 bytes. Earlier lines are on the earlier steps.
finish() {
  local rc=$? cmd=$BASH_COMMAND line top= rest=
  [ $rc = 0 ] || say "DRILL=FAIL step=$STEP rc=$rc cmd=${cmd:0:160}"
  while IFS= read -r line; do case $line in DRILL=*) top+=$line$'\n';; *) rest+=$line$'\n';; esac; done <<< "$MINE"
  top+=$rest
  printf %s "${top:0:600}" > /dev/termination-log
}
# wait_for <seconds> <command...>: polls until the command succeeds, fails after the time.
wait_for() { local end=$((SECONDS + $1)); shift; until "$@"; do [ $SECONDS -lt $end ] || { say "timeout: $*"; return 1; }; sleep 2; done; }
# same <a> <b>: equal and not empty. (A bare `[ x ] && [ y ]` does not stop a script under set -e when x is false.)
same() { if [ -z "$1" ] || [ "$1" != "$2" ]; then say "DIFFERENT: got ${1%% *}, expected ${2%% *}"; return 1; fi; }
port_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
port_closed() { ! port_open "$1"; }
al() { wait_for 120 mc alias set "$1" "$2" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1; }

# Postgres (steps run in the CNPG image and share the data directory and the socket with the pg sidecar)
export PATH=/usr/lib/postgresql/16/bin:$PATH
sql() { psql -h "${SOCK:-/sock}" -U postgres -d postgres -v ON_ERROR_STOP=1 -Atqc "$1"; }
rows() { sql "select count(*)||' '||md5(string_agg(id||':'||v, ',' order by id)) from canary_rows"; }
want() { sql "select $1||' '||md5(string_agg(g||':'||md5(g::text), ',' order by g)) from generate_series(1,$1) g"; }
add() { sql "insert into canary_rows select g, md5(g::text) from generate_series($1,$2) g"; }
# Closes the current WAL segment and prints its name.
switch_wal() { sql "select pg_walfile_name(pg_switch_wal())"; }
archived() { [[ ! "$(sql "select coalesce(last_archived_wal,'0') from pg_stat_archiver")" < "$1" ]]; }
backups() { barman-cloud-backup-list --endpoint-url "$1" --format json s3://cnpg canary | grep -o '"backup_id": *"[0-9T]*"' | grep -o '[0-9]\{8\}T[0-9]\{6\}' | sort -u; }
# restored_rows <backup id>: restores from old MinIO, replays all WAL it can find, prints "count md5".
restored_rows() {
  local d=/restore/$1-$RANDOM out
  mkdir -p "$d" /tmp/rsock; chmod 700 "$d"
  barman-cloud-restore --endpoint-url $A s3://cnpg canary "$1" "$d" >&2
  touch "$d/recovery.signal"
  echo "restore_command = 'barman-cloud-wal-restore --endpoint-url $A s3://cnpg canary %f %p'" >> "$d/postgresql.auto.conf"
  pg_ctl -D "$d" -w -t 300 -l "$d.log" -o "-c unix_socket_directories=/tmp/rsock -c listen_addresses= -c archive_mode=off" start >&2 || { tail -15 "$d.log" >&2; return 1; }
  SOCK=/tmp/rsock wait_for 300 recovered
  out=$(SOCK=/tmp/rsock rows)
  pg_ctl -D "$d" -m immediate stop >&2
  rm -rf "$d"
  echo "$out"
}
recovered() { [ "$(sql "select pg_is_in_recovery()")" = f ]; }

# rclone is what the off-site mirror runs. /work/azure stands in for the Azure container.
s3_remote() { local n=$1; export "RCLONE_CONFIG_${n}_TYPE=s3" "RCLONE_CONFIG_${n}_PROVIDER=Minio" "RCLONE_CONFIG_${n}_ENDPOINT=$2" "RCLONE_CONFIG_${n}_ENV_AUTH=true"; }
offsite() { local from=$1 bucket=$2; shift 2; rclone sync "$from:$bucket" "/work/azure/$bucket" --checksum --transfers 4 --checkers 8 --use-server-modtime "$@"; }
# Number of files the off-site mirror would delete if it ran now. An rclone error fails the step.
would_delete() {
  local n=0 line
  offsite "$1" "$2" --dry-run > /tmp/dry.log 2>&1 || { tail -5 /tmp/dry.log >&2; return 1; }
  while IFS= read -r line; do case "$line" in *"Skipped delete"*) n=$((n+1));; esac; done < /tmp/dry.log
  echo $n
}
