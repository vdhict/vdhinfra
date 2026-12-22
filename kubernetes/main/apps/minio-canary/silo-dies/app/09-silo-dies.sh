. /s/lib.sh; trap finish EXIT
touch $CTL/kill-9100; wait_for 60 port_closed 9100
f=$(sql "select failed_count from pg_stat_archiver")
add 14001 16000; w=$(switch_wal); echo "$w" > /work/wal-queued
failing() { [ "$(sql "select failed_count from pg_stat_archiver")" -gt "$f" ]; }
wait_for 240 failing
if archived "$w"; then say "WAL archived to a dead server"; exit 1; fi
say "Silo killed; the database keeps writing, WAL $w queues locally"
