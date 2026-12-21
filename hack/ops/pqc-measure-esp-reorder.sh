#!/bin/bash
# usage: pqc-measure-esp-reorder.sh --run     (without --run it only prints what it would do)
# One-off (tsk-2026-12-20-144): is ESP reordering deeper than 1023 the cause of XfrmInStateProtoError on node02?
# Creates ns pqc-reorder (pqc-esp-reorder.yaml), captures ESP headers on node02 for 80 s while iperf3 sends 4 streams for
# 60 s from node01, prints totals and removes the namespace. Changes no node, Cilium or IPsec setting; prints no keys.
# LOAD: about 2.2 Gbit/s on the uplinks of node01 and node02 for 60 s. Pick a quiet moment, not during a backup.
# How to read the result: docs/runbooks/cilium-ipsec-esp-reorder.md
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
export PATH=/opt/homebrew/bin:$PATH
NS=pqc-reorder; IFC=enp89s0; CAPTURE=80; LOAD=60
if [ "${1:-}" != "--run" ]; then sed -n '2,7p' "$0"; exit 0; fi
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"
if [ -n "$(kubectl get ns $NS --ignore-not-found -o name)" ]; then
  echo "namespace $NS already exists: another run is busy or was cut off; look first" >&2; exit 1
fi
trap 'kubectl delete ns $NS --wait=false' EXIT
kubectl apply -f "$HERE/pqc-esp-reorder.yaml"
kubectl -n $NS wait --for=condition=Ready pod --all --timeout=120s
SIP=$(kubectl -n $NS get pod server -o jsonpath='{.status.podIP}')
kubectl -n $NS exec -i capture -- python3 -I - $IFC $CAPTURE < "$HERE/pqc-esp-reorder.py" &
CAP=$!
sleep 10
kubectl -n $NS exec client -- iperf3 -c "$SIP" -t $LOAD -P 4 -J | python3 -I -c 'import sys,json
d=json.load(sys.stdin)["end"]
print("iperf3 4 streams: receiver=%.0f Mbit/s retr=%s"%(d["sum_received"]["bits_per_second"]/1e6,d["sum_sent"].get("retransmits")))' \
  || echo "iperf3 failed: the result below is without the load"
wait $CAP
