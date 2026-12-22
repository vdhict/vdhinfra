. /s/lib.sh; trap finish EXIT
# Runbook steps 4 and 5: old MinIO takes over, the queue drains, new base backup at once.
echo $A > $CTL/endpoint
wait_for 300 archived "$(</work/wal-queued)"
say "queued WAL archived to old MinIO"
# The gap is one missing file (exit 1 = not found), not an archive that cannot be read.
fetch() { barman-cloud-wal-restore --endpoint-url $A s3://cnpg canary "$1" "/tmp/$1"; }
fetch "$(</work/wal-queued)"; rc=0; fetch "$(</work/wal-gap)" || rc=$?
[ $rc = 1 ] || { say "control MISSED: gap WAL on old MinIO gives $rc, expected 1"; exit 1; }
# Control: base backup 1 must stop at the gap (12000 of 16000 rows), or the drill does not test what it says.
got=$(restored_rows "$(</work/base1)"); [ "$got" = "$(want 12000)" ] || { say "control MISSED: across the gap got ${got%% *} rows, expected 12000"; exit 1; }
say "control ok: recovery from base backup 1 stops at the gap, 12000 of 16000 rows"
barman-cloud-backup --immediate-checkpoint --endpoint-url $A -h /sock -U postgres -d postgres s3://cnpg canary
add 16001 18000; w=$(switch_wal); wait_for 240 archived "$w"
backups $A > /tmp/all; [ "$(wc -l < /tmp/all)" = 2 ]; b2=$(tail -1 /tmp/all); [ "$b2" != "$(</work/base1)" ]
got=$(restored_rows "$b2"); same "$got" "$(want 18000)"; same "$got" "$(rows)"
say "base backup 2 on old MinIO restores all 18000 rows"
