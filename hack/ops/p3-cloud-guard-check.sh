#!/usr/bin/env bash
# tsk-2026-12-15-107 p3 cloud guard (Loki rules only, no Cilium restart). Read-only post-check + rollback hint.
# Usage: p3-cloud-guard-check.sh            (needs kubectl via mise; port-forwards loki-0 locally)
# Exit 0 = guard sees the flows and rule group is loaded; 1 = not; then: git revert the PR commit (Flux restores).
set -u
kubectl port-forward -n observability loki-0 13100:3100 >/dev/null 2>&1 & PF=$!
trap 'kill $PF 2>/dev/null' EXIT
for _ in $(seq 1 20); do curl -sf -m 2 http://127.0.0.1:13100/ready >/dev/null && break; sleep 1; done
curl -sf -m 2 http://127.0.0.1:13100/ready >/dev/null || { echo 'RED: Loki not reachable, nothing measured'; exit 2; }
q(){ curl -s -G --data-urlencode "query=$1" http://127.0.0.1:13100/loki/api/v1/query | python3 -c 'import json,sys;r=json.load(sys.stdin)["data"]["result"];print(sum(float(x["value"][1]) for x in r) if r else 0)'; }
rc=0
runs=$(q 'sum(count_over_time({namespace="observability", pod=~"hubble-baseline.*"} | json | kind="hubble-baseline-run" | nodes="6" [30m]))')
echo "complete baseline runs (6 nodes) in 30m: $runs (need >=3)"; python3 -c "import sys;sys.exit(0 if float('$runs')>=3 else 1)" || rc=1
rules=$(kubectl exec -n observability loki-0 -- sh -c 'grep -c "FamilyP3CloudFlowWithoutAttemptLine" /etc/loki/rules/fake/*' 2>/dev/null | paste -sd+ | bc 2>/dev/null)
echo "rule loaded in loki-0: ${rules:-0} (need >=1)"; [ "${rules:-0}" -ge 1 ] || rc=1
firing=$(q 'sum(count_over_time({namespace="observability", pod=~"hubble-baseline.*"} | json | kind="hubble-baseline" | src_wl="hermes-profiel-3" | dst_ns="reserved" | dst_wl=~".*world.*" | port="443" [1h]))')
echo "p3 world:443 flows last hour (info; >0 needs a cloud_attempt line): $firing"
exit $rc
