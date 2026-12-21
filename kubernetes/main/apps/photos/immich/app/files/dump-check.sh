#!/bin/sh
# Read-only age and sanity check of Immich's own nightly database dump (v4 built-in "Database Dump" job: daily 02:00,
# last 14 kept, written to <media location>/backups as immich-db-backup-<time>-v<ver>-pg<ver>.sql.gz, first as *.tmp and
# renamed when complete; docs.immich.app/administration/backup-and-restore).
# Exit 0 only when the newest finished dump is young enough, big enough and a valid gzip stream. Writes and deletes nothing.
# Usage: dump-check.sh <backups dir>; MAX_AGE_HOURS (default 26), MIN_BYTES (default 1024), NOW (epoch, for tests).
set -u
dir=${1:?usage: dump-check.sh <backups dir>}
max_age=$(( ${MAX_AGE_HOURS:-26} * 3600 ))
min_bytes=${MIN_BYTES:-1024}
now=${NOW:-$(date +%s)}

[ -d "$dir" ] || { echo "FAIL: $dir is not a directory"; exit 1; }
# Only finished dumps: the exact name pattern, so a half-written *.tmp is never the newest.
newest=$(ls -t "$dir"/immich-db-backup-*.sql.gz 2>/dev/null | head -n 1)
[ -n "$newest" ] || { echo "FAIL: no finished dump in $dir"; exit 1; }
mtime=$(date -r "$newest" +%s)
size=$(wc -c < "$newest" | tr -d ' ')
age=$(( now - mtime ))
echo "newest: $(basename "$newest") size=$size age_s=$age"
[ "$age" -le "$max_age" ] || { echo "FAIL: newest dump is older than ${MAX_AGE_HOURS:-26} h"; exit 1; }
[ "$size" -ge "$min_bytes" ] || { echo "FAIL: newest dump is smaller than $min_bytes bytes"; exit 1; }
gzip -t "$newest" 2>/dev/null || { echo "FAIL: newest dump is not a valid gzip file"; exit 1; }
echo "OK"
