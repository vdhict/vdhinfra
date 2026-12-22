. /s/restic-lib.sh
mkdir -p /work/rd; for i in $(seq 1 40); do dd if=/dev/urandom of=/work/rd/f$i bs=1048576 count=4 status=none; done
R=s3:http://127.0.0.1:9000/restic
restic -q -r $R init; restic -q -r $R backup /work/rd; say "restic backup on A ok"
