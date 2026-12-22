. /s/lib.sh; trap finish EXIT
# Runbook step 1: had the off-site mirror run now, it would delete there what old MinIO lacks. Control: must be seen.
s3_remote OLD $A
w=$(</work/wal-gap)
for x in cnpg volsync; do
  key=canary/wals/${w:0:16}/$w; [ $x = cnpg ] || key=snapshots/$(</work/snap-two)
  n=$(would_delete OLD $x)
  grep -qF "$key: Skipped delete" /tmp/dry.log || { say "control MISSED: deletion of the uncopied file in $x not seen"; exit 1; }
  say "control ok: off-site mirror would delete $n files in $x, the uncopied one among them"
done
export RESTIC_REPOSITORY=s3:$A/volsync
restic -q unlock; restic -q check --read-data
restic -q snapshots --json > /tmp/snaps   # one backup, and not number two
[ "$(grep -o '"id":"[0-9a-f]*"' /tmp/snaps | wc -l)" = 1 ] || { say "control MISSED: expected one restic backup on old MinIO"; exit 1; }
if grep -qF "$(</work/snap-two)" /tmp/snaps; then say "control MISSED: restic backup two should be absent"; exit 1; fi
restic -q restore latest --tag one --target /work/one; ( cd /work/one/work/rd; sha256sum -c /work/one.sha --quiet ); rm -rf /work/one
# Other data than backup two, so deduplication cannot hide a file that is missing later.
mkdir -p /work/rd3; dd if=/dev/urandom of=/work/rd3/g bs=1048576 count=8 status=none
restic -q backup --tag three /work/rd3
say "old MinIO: restic repository sound, backup one restores, new backup ok"
