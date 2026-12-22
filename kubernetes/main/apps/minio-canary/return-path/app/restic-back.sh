. /s/restic-lib.sh
R=s3:http://127.0.0.1:9000/restic
restic -q -r $R check --read-data; restic -q -r $R restore latest --target /work/out
( cd /work/out/work/rd; sha256sum -c /work/rd.sha --quiet )
say "restic check --read-data and restore from old MinIO ok"
restic -q -r $R backup /work/rd
say "new restic backup on old MinIO ok"
say "RETURNPATH=PASS"
