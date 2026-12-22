. /s/lib.sh; al
mkdir -p /work/src
for i in $(seq 1 200); do gen /work/src/s$i 1; done
for i in $(seq 1 4); do gen /work/src/big$i 256; done
mc mb a/plain a/enc a/restic >/dev/null; mc encrypt set sse-s3 a/enc >/dev/null
mc cp --quiet --recursive /work/src/ a/plain/ >/dev/null
for i in $(seq 1 50); do mc cp --quiet /work/src/s$i a/enc/e$i >/dev/null; done
printf '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["s3:*"],"Resource":["arn:aws:s3:::plain","arn:aws:s3:::plain/*"]}]}' > /tmp/p.json
mc admin policy create a plain-rw /tmp/p.json >/dev/null; mc admin user add a app "$USER_SK" >/dev/null; mc admin policy attach a plain-rw --user app >/dev/null
say "seed ok"
