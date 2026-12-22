. /s/lib.sh; trap finish EXIT
# Runbook step 7: what off-site has and MinIO lacks comes back first, then the mirror may run.
export RCLONE_S3_NO_CHECK_BUCKET=true RESTIC_REPOSITORY=s3:$A/volsync; s3_remote OLD $A
rclone copy /work/azure/volsync OLD:volsync --checksum
restic -q check --read-data
restic -q restore latest --tag two --target /work/two; ( cd /work/two/work/rd; sha256sum -c /work/two.sha --quiet )
say "restic backup two is back and restores"
for x in cnpg volsync; do n=$(would_delete OLD $x); [ "$n" = 0 ] || { say "off-site mirror would still delete $n in $x"; exit 1; }; done
for x in cnpg volsync; do offsite OLD $x; done
say "off-site mirror resumed: 0 deletions"
say "DRILL=PASS"
