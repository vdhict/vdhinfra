# The standby worker of the runbook: `mc mirror --watch` of the WAL bucket, Silo to old MinIO. Starts and stops on a file.
. /s/lib.sh
P=0; trap '[ $P = 0 ] || kill -9 $P; exit 0' TERM
until [ -e $CTL/watch-go ]; do sleep 1; done
al a $A; al b $B
mc mirror --quiet --watch --preserve --overwrite b/cnpg a/cnpg >/dev/null & P=$!
until [ -e $CTL/watch-stop ]; do kill -0 $P || { echo "watch stopped by itself"; exit 1; }; sleep 1; done
kill $P; wait $P || true; P=0; touch $CTL/watch-stopped
while :; do sleep 1; done
