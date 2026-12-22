#!/usr/bin/env bash
# The Studio (172.16.2.200) must not be recorded as "world": the cloud guard reads world:443 as a cloud connection
# (tsk-2026-12-22-127). Runs the jq program of hubble-baseline.sh on two made-up flows. Needs jq.
set -euo pipefail
S="$(dirname "$0")/../../kubernetes/main/apps/observability/hubble-baseline/app/files/hubble-baseline.sh"
JQ=$(awk "/^JQ='/{f=1;next} f && /\| \. \+ \{ws: \\\$ws\}'/{print \"| . + {ws: \$ws}\"; exit} f" "$S")
flow() { printf '{"node_name":"n","flow":{"source":{"namespace":"family-ai","workloads":[{"name":"%s"}]},"destination":{"labels":[%s]},"l4":{"TCP":{"destination_port":443}},"traffic_direction":"EGRESS","verdict":"FORWARDED"}}\n' "$1" "$2"; }
got=$( { flow local '"cidr:172.16.2.200/32","reserved:world"'; flow cloud '"fqdn:api.anthropic.com","reserved:world"'; } \
  | jq -nrc --arg ws t "$JQ" | jq -r 'select(.kind=="hubble-baseline") | .src_wl + "=" + .dst_wl' | sort | tr '\n' ' ')
echo "$got"
[ "$got" = "cloud=world local=studio " ] || { echo "FAIL"; exit 1; }
echo "ok"
