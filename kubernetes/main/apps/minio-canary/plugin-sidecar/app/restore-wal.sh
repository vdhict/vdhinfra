# restore_command: ask the sidecar for a segment. $1 = name, $2 = destination, relative to the data directory.
set -u
f=$1 d=$(pwd)/$2
rm -f "/work/rres/$f"
echo "$d" > "/work/rreq/$f.part" && mv "/work/rreq/$f.part" "/work/rreq/$f"
for _ in $(seq 120); do
  [ -e "/work/rres/$f" ] && { rc=$(cat "/work/rres/$f"); rm -f "/work/rres/$f"; exit "${rc:-1}"; }
  sleep 1
done
exit 1
