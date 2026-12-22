# Silo as a sidecar that can start late and die for good. SIGKILL of the server only: this shell stays, so the kubelet
# does not bring it back. $1 = port, $2 = file to wait for (or -).
P=0; trap '[ $P = 0 ] || kill -9 $P; exit 0' TERM
[ "$2" = - ] || until [ -e "$2" ]; do sleep 1; done
silo server /data --address "127.0.0.1:$1" --console-address "127.0.0.1:$(($1 + 1))" & P=$!
until [ -e "/work/ctl/kill-$1" ]; do kill -0 $P || { echo "server $1 stopped by itself"; break; }; sleep 1; done
kill -9 $P; wait $P; P=0
while :; do sleep 1; done
