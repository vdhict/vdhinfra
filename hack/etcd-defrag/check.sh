#!/usr/bin/env bash
# Read only: is etcd fit for the next defrag, and in which order (docs/runbooks/etcd-defrag.md)? Fails unless three
# distinct members answer, agree on leader and term, the leader is one of them, none is a learner or reports an
# error, no member is more than LAG entries behind, and there is no alarm. Prints the order, leader last.
# Test without a cluster: check.sh --from <status-output-file>
set -euo pipefail
NODES=${NODES:-172.16.2.84,172.16.2.85,172.16.2.86}
LAG=${LAG:-1000}
if [ "${1:-}" = --from ]; then
  status=$(cat "${2:?}")
else
  status=$(talosctl -n "$NODES" etcd status)
  alarms=$(talosctl -n "$NODES" etcd alarm list)
  [ -z "$(echo "$alarms" | awk 'NR>1 || !/MEMBER/' | tr -d '[:space:]')" ] || { echo "NOT OK: etcd alarm"; exit 1; }
fi
echo "$status" | awk -v lag="$LAG" '
  NR > 1 && NF {
    if (NF != 14 || $12 != "false") { why = why " bad-line(" $1 ")"; next }
    ip[++n] = $1; member[$2] = $1; m[$1] = $2; pct[$1] = $7; leader[$8] = 1; term[$10] = 1
    idx[$1] = $9; applied[$1] = $11; if ($9 + 0 > top) top = $9 + 0
  }
  END {
    for (x in member) members++
    for (x in leader) { leaders++; l = x }
    for (x in term) terms++
    if (n != 3 || members != 3) why = why " members=" members + 0
    if (leaders != 1 || !(l in member)) why = why " leader"
    if (terms != 1) why = why " terms-differ"
    for (i = 1; i <= n; i++) if (top - applied[ip[i]] > lag) why = why " lagging(" ip[i] ")"
    if (why != "") { print "NOT OK:" why; exit 1 }
    order = ""
    for (i = 1; i <= n; i++) { a = ip[i]; print a " in use " pct[a] (m[a] == l ? " leader" : ""); if (m[a] != l) order = order a " " }
    print "OK order: " order member[l]
  }'
