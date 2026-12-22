. /s/lib.sh; trap finish EXIT
export RESTIC_REPOSITORY=s3:$B/volsync
dd if=/dev/urandom of=/work/rd/f1 bs=1048576 count=2 status=none
restic -q backup --tag two /work/rd; ( cd /work/rd; sha256sum f* ) > /work/two.sha
restic -q snapshots --tag two --json | grep -o '"id":"[0-9a-f]\{64\}"' | cut -d'"' -f4 > /work/snap-two; [ "$(wc -l < /work/snap-two)" = 1 ]
s3_remote SILO $B; for x in cnpg volsync; do offsite SILO $x; done
say "restic backup two is on Silo and off-site only"
