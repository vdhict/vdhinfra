#!/usr/bin/env bash
# Run every promtool unit test in hack/promtool-tests against the PrometheusRule it is about.
# A test file without a line in the table below fails the run, so a new test cannot be forgotten.
# Needs promtool and yq (mikefarah v4) on PATH; override with PROMTOOL and YQ.
# Usage: hack/ci/promtool-tests.sh [repo-root]
set -euo pipefail
root=$(cd "${1:-.}" && pwd)
PROMTOOL=${PROMTOOL:-promtool}
YQ=${YQ:-yq}
command -v "$YQ" >/dev/null 2>&1 || { echo "promtool-tests: yq (mikefarah v4) not found: '$YQ'. Install it or set YQ=/path/to/yq." >&2; exit 2; }
tests="$root/hack/promtool-tests"
apps=kubernetes/main/apps

# test name | PrometheusRule (or plain rules file) | mode
# mode: strip = annotations removed, keep = annotations kept, group:<name> = only that group, stripped, plain = copy as is
table="
admission-alerts|$apps/observability/admission-alerts/app/prometheusrule.yaml|strip
advisory-check|$apps/pp-advisory/prometheusrule.yaml|strip
afvalkalender-bron|$apps/home-automation/home-assistant/app/prometheusrule-afval.yaml|strip
ceph-node-diskspace|$apps/rook-ceph/rook-ceph-cluster/app/prometheusrule.yaml|group:nodes
aiops-mac-heartbeat|$apps/observability/aiops/app/prometheusrule.yaml|strip
aiops-pka-checker|$apps/observability/aiops/app/prometheusrule.yaml|strip
aiops-renovate-landed|$apps/observability/aiops/app/prometheusrule.yaml|strip
cilium-l2-rules|$apps/observability/cilium-l2-rules/app/prometheusrule.yaml|strip
cnpg-retention|$apps/devtools/forge-pg/app/prometheusrule.yaml|strip
cronjob-failure-team|$apps/observability/cronjob-failure-team/app/prometheusrule.yaml|strip
esphome-pqc-proxy|$apps/observability/blackbox-exporter/app/prometheusrule.yaml|strip
immich-db-dump|$apps/photos/immich/app/prometheusrule.yaml|strip
ha-altijd|$apps/home-automation/ha-altijd/app/prometheusrule.yaml|strip
ha-twin-promotion|$apps/ha-twin/reseed/app/prometheusrule.yaml|strip
music-assistant-pqc-proxy|$apps/observability/blackbox-exporter/app/prometheusrule.yaml|strip
mypka-wires-heartbeat|$apps/observability/mypka-wires-alerts/app/prometheusrule.yaml|strip
nas-capacity|$apps/observability/nas-capacity-rules/app/prometheusrule.yaml|strip
renovate-postmerge|$apps/renovate/postmerge-check/app/prometheusrule.yaml|strip
silo-mirror|$apps/minio-canary/mirror-alarm/app/prometheusrule.yaml|strip
silo-standby|$apps/storage/silo-standby/app/prometheusrule.yaml|strip
teamregie-flows|$apps/observability/teamregie-flows/app/prometheusrule.yaml|keep
ups-monitoring|$apps/observability/nut-exporter/app/prometheusrule.yaml|strip
volsync-backup-age|$apps/storage/volsync/app/prometheusrule.yaml|strip
unifi-client-watch|$apps/observability/unifi-exporter/app/prometheusrule.yaml|group:unifi-client-watch
unifi-gateway|$apps/observability/unifi-exporter/app/prometheusrule.yaml|strip
zigbee-coordinator|hack/promtool-tests/zigbee-coordinator.rules.yaml|plain
"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# One test: print the result, return 1 on failure. Runs in its own directory, so the tests can run at the same time.
run_one() {
  local file=$1 name line source mode dir rules
  name=$(basename "$file" .test.yaml)
  line=$(awk -F'|' -v n="$name" '$1 == n' <<<"$table")
  [ -n "$line" ] || { echo "FAIL $name: no line in the table of hack/ci/promtool-tests.sh"; return 1; }
  IFS='|' read -r _ source mode <<<"$line"
  [ -f "$root/$source" ] || { echo "FAIL $name: $source does not exist"; return 1; }
  dir="$work/$name.d"
  mkdir "$dir"
  cp "$file" "$dir/"
  rules="$dir/$("$YQ" '.rule_files[0]' "$file")"
  case "$mode" in
    strip) "$YQ" '.spec | del(.groups[].rules[].annotations)' "$root/$source" >"$rules" ;;
    keep) "$YQ" '.spec' "$root/$source" >"$rules" ;;
    group:*) G="${mode#group:}" "$YQ" '{"groups": [.spec.groups[] | select(.name == strenv(G)) | del(.rules[].annotations)]}' "$root/$source" >"$rules" ;;
    plain) cp "$root/$source" "$rules" ;;
    *) echo "FAIL $name: unknown mode $mode"; return 1 ;;
  esac
  # promtool accepts an empty rules file, and then every "no alert expected" case passes for the wrong reason.
  if ! [ "$("$YQ" '[.groups[].rules[]] | length' "$rules")" -gt 0 ]; then
    echo "FAIL $name: no rules in $source ($mode)"
    return 1
  fi
  if (cd "$dir" && "$PROMTOOL" test rules "$name.test.yaml") >"$dir/out" 2>&1; then
    echo "ok   $name"
  else
    echo "FAIL $name"
    sed 's/^/     /' "$dir/out"
    return 1
  fi
}

pids=() names=()
for file in "$tests"/*.test.yaml; do
  [ -e "$file" ] || { echo "no tests found in $tests" >&2; exit 1; }
  name=$(basename "$file" .test.yaml)
  run_one "$file" >"$work/$name.log" 2>&1 &
  pids+=($!) names+=("$name")
done
failed=0
# A table line without its test file means coverage was dropped by a rename or delete.
while IFS='|' read -r name _; do
  [ -z "$name" ] || [ -f "$tests/$name.test.yaml" ] || { echo "FAIL $name: in the table, but $name.test.yaml is gone"; failed=$((failed + 1)); }
done <<<"$table"
for i in "${!pids[@]}"; do
  wait "${pids[$i]}" || failed=$((failed + 1))
  cat "$work/${names[$i]}.log"
done
echo "${#pids[@]} tests run, $failed failed"
[ "$failed" -eq 0 ]
