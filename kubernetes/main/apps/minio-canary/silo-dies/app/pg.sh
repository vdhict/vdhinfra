# The database: keeps running through the whole drill. Archives to whatever address /work/ctl/endpoint holds (in
# production the Service name stays and its pod changes).
. /s/lib.sh
mkdir -p $CTL; echo $B > $CTL/endpoint
until [ -e $CTL/buckets ]; do sleep 1; done
initdb -D /pgdata/db -U postgres -E UTF8 --locale=C --auth=trust >/dev/null
trap 'pg_ctl -D /pgdata/db -m immediate stop; exit 0' TERM
postgres -D /pgdata/db -c unix_socket_directories=/sock -c listen_addresses= -c archive_mode=on -c "archive_command=/bin/bash /s/archive.sh %p" &
wait $!
