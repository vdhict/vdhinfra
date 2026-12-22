#!/usr/bin/env bash
# Cilium minor trial on the throwaway cluster of lab.sh (tsk-2026-12-21-135): production's version, the last patch of
# its minor, the target, an agent restart, and back. Stops at the first red step; the cluster stays up for a look.
# Run on vdhwslin01: ./cilium-trial.sh   (log: $LAB/log/cilium-trial-<UTC>.log). Clean up: ./lab.sh down --wipe
set -euo pipefail
export LAB=${LAB:-/data/cilium-trial}
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/drill.sh"
FROM=${FROM:-1.19.8}   # production, kubernetes/main/apps/kube-system/cilium/app/ocirepository.yaml
PATCH=${PATCH:-1.19.12}
TO=${TO:-1.20.6}

lb() {   # lb <pool apiVersion>: an L2 announced LoadBalancer address answers from outside the cluster
  k apply -f - >/dev/null <<YAML
apiVersion: cilium.io/$1
kind: CiliumLoadBalancerIPPool
metadata: {name: l2-pool}
spec:
  allowFirstLastIPs: "Yes"
  blocks: [{start: $NET.200, stop: $NET.209}]
---
apiVersion: cilium.io/v2alpha1
kind: CiliumL2AnnouncementPolicy
metadata: {name: l2-policy}
spec: {interfaces: ["^eth0$"], loadBalancerIPs: true, nodeSelector: {matchLabels: {kubernetes.io/os: linux}}}
---
apiVersion: v1
kind: Service
metadata: {name: web-lb}
spec: {type: LoadBalancer, selector: {app: web}, ports: [{port: 80, targetPort: 8080}]}
YAML
  try 90 "web-lb has an address" lb_ip
  try 60 "web-lb answers from outside" inns curl -fsm2 "http://$(lb_ip)/hostname"
}
lb_ip() { k get svc web-lb -o jsonpath='{.status.loadBalancer.ingress[0].ip}' | grep .; }

check() { datapath; lb "$1"; gaps; k get pods -n kube-system -l k8s-app=cilium --no-headers | awk '{print "agent", $1, $2, $3, "restarts", $4}'; }

trial() {
  fetch; ns_up; gen; vm_up; build
  say "== $FROM, as production"; cilium "$FROM"; workload; check v2alpha1
  say "== $PATCH"; cilium "$PATCH"; check v2alpha1
  say "== $TO"; cilium "$TO"; check v2alpha1
  say "== agent restart on every node (tsk-2026-12-21-505)"
  k -n kube-system rollout restart ds/cilium >/dev/null
  try 600 "agents back" k -n kube-system rollout status ds/cilium --timeout=5s
  check v2
  say "== back to $PATCH"; cilium "$PATCH"; check v2
  say "TRIAL DONE"
}

mkdir -p "$LAB/log"
trial 2>&1 | tee "$LAB/log/cilium-trial-$(date -u +%Y%m%dT%H%M%SZ).log"
