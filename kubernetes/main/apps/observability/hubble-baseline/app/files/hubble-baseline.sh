#!/bin/bash
# S0 baseline (tsk-2026-10-05-017, R2 audit of tsk-2026-12-20-506). Read only: asks Hubble relay for the flows of one
# aligned 120 s window (no state, no overlap), keeps namespace, workload, port, protocol, direction and verdict, prints
# one JSON line per tuple to stdout (promtail ships it to Loki, retention 14 d). No IP, pod name, label or payload is
# printed; reply packets are skipped. Query in Loki: {namespace="observability", pod=~"hubble-baseline.*"}.
set -euo pipefail
RELAY="${RELAY:-hubble-relay.kube-system.svc.cluster.local.:80}"
WIN="${WIN:-120}"
now=$(date +%s); end=$(( now / WIN * WIN )); start=$(( end - WIN ))
iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }
MASK="source.namespace,source.workloads,source.labels,destination.namespace,destination.workloads,destination.labels,l4,verdict,traffic_direction,is_reply,Type"
JQ='
def ep($s): if (($s.namespace // "") != "") then [$s.namespace, (($s.workloads // []) | map(.name) | sort | join(",") | if . == "" then "-" else . end)]
  else ["reserved", (($s.labels // []) | map(select(startswith("reserved:")) | sub("reserved:"; "")) | sort | join(",") | if . == "" then "unknown" else . end)] end;
def l4: (.l4 // {}) as $x | if $x.TCP then ["TCP", ($x.TCP.destination_port // 0)] elif $x.UDP then ["UDP", ($x.UDP.destination_port // 0)]
  elif $x.SCTP then ["SCTP", ($x.SCTP.destination_port // 0)] elif $x.ICMPv4 then ["ICMPv4", 0] elif $x.ICMPv6 then ["ICMPv6", 0] else ["other", 0] end;
[ .[] | .flow | select(. != null and .is_reply != true) | ep(.source) + ep(.destination) + l4 + [(.traffic_direction // "?"), (.verdict // "?")] ]
| (length) as $total
| group_by(.) | map({src_ns: .[0][0], src_wl: .[0][1], dst_ns: .[0][2], dst_wl: .[0][3], proto: .[0][4], port: .[0][5], dir: .[0][6], verdict: .[0][7], n: length})
| ([{kind: "hubble-baseline-run", flows: $total, tuples: length}] + map(. + {kind: "hubble-baseline"})) | .[] | . + {ws: $ws, we: $we}'
hubble observe --server "$RELAY" --all --since "$(iso $start)" --until "$(iso $end)" -o json --field-mask "$MASK" \
  | jq -c -s --arg ws "$(iso $start)" --arg we "$(iso $end)" "$JQ"
