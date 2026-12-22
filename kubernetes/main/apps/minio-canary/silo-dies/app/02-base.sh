. /s/lib.sh; trap finish EXIT
wait_for 120 sql "select 1" >/dev/null
sql "create table canary_rows(id int primary key, v text)"; add 1 10000
barman-cloud-backup --immediate-checkpoint --endpoint-url $B -h /sock -U postgres -d postgres s3://cnpg canary
backups $B > /work/base1; [ "$(wc -l < /work/base1)" = 1 ]
say "base backup 1 on Silo ok"
touch $CTL/watch-go
