#!/bin/bash
# S0 baseline (tsk-2026-10-05-017, R2 audit of tsk-2026-12-20-506). Read only: follows the live flows of Hubble relay and
# prints, per window of WIN seconds, one JSON line per tuple (namespace, workload, port, protocol, direction, verdict,
# count) to stdout; promtail ships it to Loki (retention 14 d). No IP, pod name, label or payload; replies are skipped.
# Why follow and not look back: each node keeps only 4095 flows, which is 20 s on the busiest node (197 flows/s, measured
# 2026-12-21), so asking afterwards for a 120 s window silently misses the busiest nodes.
# --last 0 = from now on; --all would replay the whole buffer in every window and count it again (measured: 26008
# instead of 1695 flows in 4 s).
# The run line counts the nodes that answered and the flows Hubble says it lost: a hole must be visible.
# Query in Loki: {namespace="observability", pod=~"hubble-baseline.*"}.
set -uo pipefail
RELAY="${RELAY:-hubble-relay.kube-system.svc.cluster.local.:80}"
WIN="${WIN:-120}"
MAX_WINDOWS="${MAX_WINDOWS:-0}" # 0 = until stopped; a number is for a test
iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }
MASK="source.namespace,source.workloads,source.labels,destination.namespace,destination.workloads,destination.labels,l4,verdict,traffic_direction,is_reply,node_name,Type"
JQ='
def ep($s): if (($s.namespace // "") != "") then [$s.namespace, (($s.workloads // []) | map(.name) | sort | join(",") | if . == "" then "-" else . end)]
  # The Studio is not the internet: without this it reads as "world" and the cloud guard fires on a local turn.
  elif (($s.labels // []) | index("cidr:172.16.2.200/32")) then ["reserved", "studio"]
  else ["reserved", (($s.labels // []) | map(select(startswith("reserved:")) | sub("reserved:"; "")) | sort | join(",") | if . == "" then "unknown" else . end)] end;
def l4: (.l4 // {}) as $x | if $x.TCP then ["TCP", ($x.TCP.destination_port // 0)] elif $x.UDP then ["UDP", ($x.UDP.destination_port // 0)]
  elif $x.SCTP then ["SCTP", ($x.SCTP.destination_port // 0)] elif $x.ICMPv4 then ["ICMPv4", 0] elif $x.ICMPv6 then ["ICMPv6", 0] else ["other", 0] end;
reduce inputs as $m ({t: {}, nodes: {}, flows: 0, lost: 0};
  if $m.flow then
    (if $m.node_name then .nodes[$m.node_name] = 1 else . end)
    | if $m.flow.is_reply == true then .
      else .flows += 1 | .t[$m.flow | ep(.source) + ep(.destination) + l4 + [(.traffic_direction // "?"), (.verdict // "?")] | tojson] += 1 end
  elif $m.lost_events then .lost += (($m.lost_events.num_events_lost // 0) | tonumber)
  else . end)
| . as $r | ({kind: "hubble-baseline-run", flows: $r.flows, tuples: ($r.t | length), nodes: ($r.nodes | length), lost: $r.lost},
  ($r.t | to_entries[] | .value as $n | [["src_ns", "src_wl", "dst_ns", "dst_wl", "proto", "port", "dir", "verdict"], (.key | fromjson)]
    | transpose | map({(.[0]): .[1]}) | add | {kind: "hubble-baseline"} + . + {n: $n}))
| . + {ws: $ws}'
n=0
while :; do
  ws=$(iso)
  timeout -s INT "$WIN" hubble observe --server "$RELAY" --last 0 --follow -o json --field-mask "$MASK" \
    | jq -c -n --arg ws "$ws" "$JQ"
  rc=("${PIPESTATUS[@]}")
  # timeout ends a good window with 124. Anything else means the stream broke: stop, so the restart is visible.
  if [ "${rc[0]}" != 124 ] || [ "${rc[1]}" != 0 ]; then
    echo "hubble-baseline: stream broke (hubble ${rc[0]}, jq ${rc[1]})" >&2
    exit 1
  fi
  n=$((n + 1))
  [ "$MAX_WINDOWS" = "$n" ] && exit 0
done
