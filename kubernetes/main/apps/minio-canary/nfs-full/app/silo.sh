# Silo on the NFS share; /work/kill-silo stops it for good, so that its metadata can be removed.
set -eu
export HOME=/tmp
P=0; trap '[ $P = 0 ] || kill -9 $P; exit 0' TERM
silo server /data --address 127.0.0.1:9100 --console-address 127.0.0.1:9101 & P=$!
until [ -e /work/kill-silo ]; do kill -0 $P || exit 1; sleep 1; done
kill $P 2>/dev/null || true; wait $P || true; P=0
: > /work/silo-stopped
while :; do sleep 1; done
