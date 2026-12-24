# archive_command: hand the segment to the sidecar and wait for its answer, as the plugin does over gRPC.
set -u
p=$1 f=$2
rm -f "/work/ack/$f"
cp "$p" "/work/spool/$f.part" && mv "/work/spool/$f.part" "/work/spool/$f" || exit 1
for _ in $(seq 120); do
  [ -e "/work/ack/$f" ] && { rc=$(cat "/work/ack/$f"); rm -f "/work/ack/$f"; exit "${rc:-1}"; }
  sleep 1
done
exit 1
