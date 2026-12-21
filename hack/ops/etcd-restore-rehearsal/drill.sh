#!/usr/bin/env bash
# Steps of the etcd restore rehearsal on the lab.sh cluster. Each step is one subcommand, so a red step can be looked at
# and rerun. Order: see README.md. Never point this at production: it only uses the kubeconfig and talosconfig in $LAB.
set -euo pipefail
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lab.sh"
CILIUM=${CILIUM:-1.19.8}

t() { inns talosctl "$@"; }
k() { inns kubectl "$@"; }
say() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
# try <seconds> <what> <cmd...>: poll every 2 s until the command succeeds
try() {
  local s=$1 w=$2 t0=$SECONDS; shift 2
  until "$@" >/dev/null 2>&1; do
    if [ $((SECONDS - t0)) -ge "$s" ]; then say "RED $w: not after ${s}s"; return 1; fi
    sleep 2
  done
  say "ok $w ($((SECONDS - t0))s)"
}
cpip() { local n; for n in "${CPS[@]}"; do printf '%s ' "${IP[$n]}"; done; }

etcd_waiting() { t -n "$1" service etcd | grep -q 'STATE .*Preparing'; }
etcd_members() { [ "$(t -n "$1" etcd members | grep -c "$NET.")" = 3 ]; }
nodes_ready() { [ "$(k get nodes --no-headers | awk '$2=="Ready"' | wc -l)" = "${#NODES[@]}" ]; }
versions_are() {   # kubelets and the three static control-plane images all on $1
  [ "$(k get nodes -o jsonpath='{range .items[*]}{.status.nodeInfo.kubeletVersion}{"\n"}{end}' | sort -u)" = "v$1" ] &&
    [ "$(k -n kube-system get pods -l tier=control-plane -o jsonpath='{range .items[*]}{.spec.containers[0].image}{"\n"}{end}' |
      sed 's/.*://' | sort | uniq -c | awk '{print $1" "$2}')" = "9 v$1" ]
}

build() {
  local n
  for n in "${NODES[@]}"; do try 60 "$n maintenance API" t -n "${IP[$n]}" -e "${IP[$n]}" get disks --insecure & done; wait
  for n in "${NODES[@]}"; do t -n "${IP[$n]}" -e "${IP[$n]}" apply-config --insecure -f "$LAB/cfg/$n.yaml" & done; wait
  try 300 "etcd on cp1 waits for bootstrap" etcd_waiting "${IP[cp1]}"
  t -n "${IP[cp1]}" -e "${IP[cp1]}" bootstrap
  try 180 "kubeconfig" t -n "${IP[cp1]}" kubeconfig "$KUBECONFIG" --force
  try 180 "apiserver readyz" k get --raw=/readyz
  try 180 "etcd 3 members" etcd_members "${IP[cp1]}"
}

cilium() {   # cilium <version>
  if ! k -n kube-system get secret cilium-ipsec-keys >/dev/null 2>&1; then
    printf '1+ rfc4106(gcm(aes)) %s 128' "$(od -An -tx1 -N36 /dev/urandom | tr -d ' \n')" |
      k -n kube-system create secret generic cilium-ipsec-keys --from-file=keys=/dev/stdin
  fi
  [ -f "$LAB/helm/cilium-$1.tgz" ] || helm pull oci://quay.io/cilium/charts/cilium --version "$1" -d "$LAB/helm"   # needs host DNS
  inns helm upgrade --install cilium "$LAB/helm/cilium-$1.tgz" -n kube-system -f "$here/cilium-values.yaml" >/dev/null
  try 600 "cilium $1 rolled out" k -n kube-system rollout status ds/cilium --timeout=5s
  try 180 "all nodes Ready" nodes_ready
}

# Workload with a one-per-second probe across the two workers, so the log shows what a running app notices.
workload() {
  k apply -f "$here/workload.yaml" >/dev/null
  try 180 "web and probe running" k rollout status deploy/web deploy/probe --timeout=3s
  k create secret generic marker --from-literal=value=before-snapshot --dry-run=client -o yaml | k apply -f - >/dev/null
  say "marker secret: $(marker)"
}
marker() { k get secret marker -o jsonpath='{.data.value}' | base64 -d; }

gaps() {   # gaps: longest pause and failures in the probe log
  k exec deploy/probe -- cat /log/probe | awk '{n++; if ($2!="ok") {f++; if (!b) b=$1; e=$1} if (p && $1-p>m) m=$1-p; p=$1}
    END {printf "probe: %d lines, %d failed (first %s, last %s), longest pause %ds\n", n, f, b, e, m}'
}

datapath() {   # new pod on each worker, DNS + service + pod traffic across nodes, and the IPsec error counters
  local tag; tag=n$(date +%s)
  k create deployment "$tag" --image=registry.k8s.io/e2e-test-images/agnhost:2.53 --replicas=2 -- /agnhost netexec --http-port=8080 >/dev/null
  k expose deployment "$tag" --port=80 --target-port=8080 >/dev/null
  try 90 "new deployment rolls out" k rollout status "deploy/$tag" --timeout=2s
  try 60 "new service answers by DNS name" k exec deploy/probe -- curl -fsm2 "http://$tag.default.svc.cluster.local/hostname"
  k delete "deploy/$tag" "svc/$tag" --wait=false >/dev/null
  try 60 "deleted pods are really gone" gone "$tag"
  k -n kube-system get pods -l k8s-app=cilium -o name | while read -r p; do
    k -n kube-system exec "$p" -c cilium-agent -- cilium-dbg encrypt status </dev/null | grep -E 'Encryption|Errors' | tr '\n' ' '; echo
  done | sort | uniq -c
}
gone() { [ -z "$(k get pods -l "app=$1" -o name)" ]; }

snap() {   # snapshot, then writes that must disappear again
  t -n "${IP[cp2]}" etcd snapshot "$LAB/pre.db"
  chmod 600 "$LAB/pre.db"
  k create secret generic marker --from-literal=value=after-snapshot --dry-run=client -o yaml | k apply -f - >/dev/null
  local i; for i in $(seq 40); do k create configmap "after-$i" --from-literal=x="$i" >/dev/null & done; wait
  say "after the snapshot: marker=$(marker), $(k get cm -o name | grep -c after-) extra configmaps, revision $(rev)"
}
rev() { k get --raw '/api/v1/namespaces/default/configmaps?limit=1' | jq -r .metadata.resourceVersion; }

up_k8s() {   # up_k8s <from> <to>: same command as track-f-step.sh F4
  t -n "${IP[cp1]}" upgrade-k8s --from "$1" --to "$2" --manifests-no-prune 2>&1 | grep -vE '^ *$|unchanged' | tail -"${TAIL:-25}"
  try 120 "kubelets and control plane on $2" versions_are "$2"
}

# Same data, but with a revision far above anything a client has seen and older revisions marked compacted. Every watch
# then gets "compacted" and lists again; without it kubelets and controllers keep waiting for a revision in the future.
bump() {
  rm -rf "$LAB/bump"
  etcdutl snapshot restore "$LAB/pre.db" --data-dir "$LAB/bump" --bump-revision 1000000000 --mark-compacted >/dev/null 2>&1
  install -m600 "$LAB/bump/member/snap/db" "$LAB/pre-bumped.db"
  etcdutl snapshot status "$LAB/pre-bumped.db" -w json
}

restore() {   # restore <old k8s version>: runbook 6.1; uses the bumped snapshot when it exists
  local db=$LAB/pre.db extra=()
  if [ -s "$LAB/pre-bumped.db" ]; then db=$LAB/pre-bumped.db; extra=(--recover-skip-hash-check); fi
  local n s0=$SECONDS
  for n in "${CPS[@]}"; do t -n "${IP[$n]}" apply-config --mode=no-reboot -f "$LAB/cfg/$n.yaml"; done
  say "control planes carry the $1 config"
  for n in "${CPS[@]}"; do
    t -n "${IP[$n]}" -e "${IP[$n]}" reset --graceful=false --reboot --system-labels-to-wipe=EPHEMERAL --wait=false &
  done; wait
  say "reset sent"; sleep 5
  for n in "${CPS[@]}"; do try 180 "$n etcd waits" etcd_waiting "${IP[$n]}" & done; wait
  t -n "${IP[cp1]}" -e "${IP[cp1]}" bootstrap --recover-from="$db" "${extra[@]}"
  try 180 "apiserver readyz" k get --raw=/readyz
  say "API back $((SECONDS - s0))s after the start"
  try 180 "etcd 3 members" etcd_members "${IP[cp1]}"
  try 180 "all nodes Ready" nodes_ready
  say "marker=$(marker), $(k get cm -o name | grep -c after- || true) extra configmaps, revision $(rev)"
}

# upgrade-k8s refuses a minor downgrade, so the workers get their old config directly. It also restarts the kubelet.
workers_back() {
  local n; for n in w1 w2; do t -n "${IP[$n]}" -e "${IP[$n]}" apply-config --mode=no-reboot -f "$LAB/cfg/$n.yaml" & done; wait
  try 120 "all on $1" versions_are "$1"
}

status() { k get nodes -o wide | awk '{print $1,$2,$5}'; k get pods -A -o wide | awk '{print $1,$2,$3,$4,$5,$6,$7,$8}' | column -t; }

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  s=${1:?step}; shift
  "$s" "$@"
fi
