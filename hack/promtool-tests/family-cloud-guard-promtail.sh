#!/usr/bin/env bash
# Promtail pipeline test for the family-cloud guard counters (chg-2026-12-16-008, wq-438).
# Not deployed. Builds a promtail config from the LIVE pipelineStages in the promtail
# HelmRelease, feeds synthetic fixed-token CRI lines (no chat text, no ids) from three
# fake pods, and asserts the promtail_custom_family_p3_* counters:
#   - only pod hermes-profiel-3-*, container app, counts;
#   - a probe-pod (family-cloud-probe-*) line with profile=p3 does NOT count (Argus rule 3);
#   - cloud_attempt=guard and profile=unknown do NOT count; anchored full-line match.
# Usage: hack/promtool-tests/family-cloud-guard-promtail.sh <promtail-binary> [port]
#   (promtail 3.5.1 = live image grafana/promtail:3.5.1; yq v4 and curl on PATH)
set -euo pipefail
PROMTAIL=${1:?promtail binary}
PORT=${2:-19080}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
HR="$REPO/kubernetes/main/apps/observability/promtail/app/helmrelease.yaml"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/fcg-promtail.XXXXXX")
cd "$WORK"

yq '.spec.values.config.snippets.pipelineStages' "$HR" > stages.yaml
job() { # $1 job $2 pod $3 file
  printf '{"job_name":"%s","static_configs":[{"targets":["localhost"],"labels":{"namespace":"family-ai","pod":"%s","container":"app","__path__":"%s"}}]}' "$1" "$2" "$WORK/$3"
}
yq -n "
  load(\"stages.yaml\") as \$s |
  .server = {\"http_listen_port\": $PORT, \"grpc_listen_port\": 0} |
  .positions.filename = \"$WORK/positions.yaml\" |
  .clients = [{\"url\": \"http://127.0.0.1:1/loki/api/v1/push\"}] |
  .scrape_configs = [$(job p3 hermes-profiel-3-5f77c78dfd-aaaaa p3.log), $(job probe family-cloud-probe-29956685-bbbbb probe.log), $(job p2 hermes-profiel-2-5f77c78dfd-ccccc p2.log)] |
  .scrape_configs[].pipeline_stages = \$s
" > promtail.yaml

T=2026-12-17T10:00:00.000000000Z
l() { printf '%s stdout F %s\n' "$T" "$1"; }
{
  l "count=cloud profile=p3"; l "count=cloud profile=p3"; l "count=local:private profile=p3"
  l "count=local:other profile=p3"; l "count=local:niveau1 profile=p3"; l "route=cloud_failed profile=p3"
  l "cloud_attempt=ok profile=p3"; l "cloud_attempt=failed profile=p3"; l "cloud_attempt=failed profile=p3"
  l "cloud_attempt=refused profile=p3"
  # must NOT count:
  l "cloud_attempt=guard profile=p3"; l "cloud_attempt=ok profile=unknown"; l "cloud_attempt=ok profile=p3 x"
  l "x cloud_attempt=ok profile=p3"; l "count=cloud profile=p3 x"; l "synthetic other line"
} > p3.log
{ l "cloud_attempt=ok profile=p3"; l "cloud_attempt=failed profile=p3"; l "count=cloud profile=p3"; } > probe.log
{ l "cloud_attempt=ok profile=p3"; l "count=cloud profile=p3"; } > p2.log

"$PROMTAIL" -config.file=promtail.yaml -dry-run > dry.out 2> dry.err &
PID=$!
trap 'kill "$PID" 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do
  curl -sf "localhost:$PORT/metrics" -o metrics.txt && grep -q 'promtail_custom_family_p3_attempt_total' metrics.txt && break
  sleep 1
done
sleep 2; curl -sf "localhost:$PORT/metrics" -o metrics.txt

fail=0
want() { # $1 metric $2 expected sum over all series
  got=$(awk -v m="$1" '$1 ~ "^"m"\\{" {s+=$NF} END {print s+0}' metrics.txt)
  if [ "$got" = "$2" ]; then echo "PASS $1 = $got"; else echo "FAIL $1 = $got (want $2)"; fail=1; fi
}
want promtail_custom_family_p3_count_lines_total 5
want promtail_custom_family_p3_count_cloud_total 2
want promtail_custom_family_p3_count_local_private_total 1
want promtail_custom_family_p3_count_local_other_total 1
want promtail_custom_family_p3_route_cloud_failed_total 1
want promtail_custom_family_p3_attempt_total 4
want promtail_custom_family_p3_attempt_failed_total 2
if grep '^promtail_custom_family_p3_' metrics.txt | grep -q 'pod="family-cloud-probe-\|pod="hermes-profiel-2-'; then
  echo "FAIL a probe-pod or p2 line was counted"; fail=1
else
  echo "PASS no series for the probe pod or p2"
fi
lines=$(grep -c . dry.out || true)
[ "$lines" -ge 21 ] && echo "PASS log lines still shipped ($lines)" || { echo "FAIL shipped lines $lines"; fail=1; }
echo "workdir $WORK"
exit $fail
