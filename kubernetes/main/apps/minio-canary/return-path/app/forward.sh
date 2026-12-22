. /s/lib.sh; al
mc mb b/plain b/enc b/restic >/dev/null; mc encrypt set sse-s3 b/enc >/dev/null
cd /tmp; mc admin cluster iam export a >/dev/null; mc admin cluster iam import b /tmp/a-iam-info.zip >/dev/null; rm -f /tmp/a-iam-info.zip
copy_live a b forward
# Control: the content check must name exactly the one object that was overwritten with other bytes of the same size.
gen /tmp/x 1; mc cp --quiet /tmp/x b/plain/s150 >/dev/null
[ "$(differ a b plain)" = s150 ] || { say "content check MISSED a same-size overwrite"; exit 1; }
mc cp --quiet a/plain/s150 b/plain/s150 >/dev/null; left=$(differ a b plain); [ -z "$left" ]
say "content check finds a same-size overwrite"
mc alias set bapp http://127.0.0.1:9100 app "$USER_SK" >/dev/null; mc ls bapp/plain >/dev/null && say "iam user works on B"
if mc ls bapp/enc >/dev/null 2>&1; then say "iam user NOT scoped on B"; exit 1; else say "iam user scoped on B"; fi
# From here B is "production": new, changed and deleted objects.
rm -rf /work/ledger
gen /tmp/n 8; for i in $(seq 1 30); do mc cp --quiet /tmp/n b/plain/new$i >/dev/null; done
gen /tmp/c 2; mc cp --quiet /tmp/c b/plain/s21 >/dev/null; gen /tmp/c 1; mc cp --quiet /tmp/c b/plain/s22 >/dev/null
for i in $(seq 1 10); do mc cp --quiet /tmp/n b/enc/enew$i >/dev/null; done
for i in $(seq 100 119); do mc rm --quiet b/plain/s$i >/dev/null; done
say "work on B ok"
