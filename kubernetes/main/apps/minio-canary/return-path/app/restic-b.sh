. /s/restic-lib.sh
dd if=/dev/urandom of=/work/rd/f1 bs=1048576 count=4 status=none; rm /work/rd/f2
R=s3:http://127.0.0.1:9100/restic
restic -q -r $R backup /work/rd; restic -q -r $R forget --keep-last 1 --prune >/dev/null; restic -q -r $R check
( cd /work/rd; sha256sum f* ) > /work/rd.sha; say "restic backup, forget and prune on B ok"
