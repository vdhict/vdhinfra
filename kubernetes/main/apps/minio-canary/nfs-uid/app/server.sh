# $1 = port, $2 = file to wait for (or -). Silo on the NFS share; /work/kill-<port> stops it for good.
set -eu
export HOME=/tmp
P=0; trap '[ $P = 0 ] || kill -9 $P; exit 0' TERM
[ "$2" = - ] || until [ -e "$2" ]; do sleep 1; done
silo server /data --address "127.0.0.1:$1" --console-address "127.0.0.1:$(($1 + 1))" >>/work/silo.log 2>&1 & P=$!
until [ -e "/work/kill-$1" ]; do kill -0 $P || break; sleep 1; done
kill $P 2>/dev/null || true; wait $P || true; P=0
: > "/work/stopped-$1"
while :; do sleep 1; done
