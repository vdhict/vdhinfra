. /s/lib.sh; trap finish EXIT
export RESTIC_REPOSITORY=s3:$B/volsync
mkdir -p /work/rd; for i in $(seq 1 20); do dd if=/dev/urandom of=/work/rd/f$i bs=1048576 count=2 status=none; done
( cd /work/rd; sha256sum f* ) > /work/one.sha
restic -q init; restic -q backup --tag one /work/rd
say "restic backup one on Silo ok"
