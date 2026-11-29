#!/usr/bin/env bash
# chg-2026-11-28-104 C7: continuous flow capture for namespace forge-drill
# from every Cilium agent (exec, no port-forward) into OUTDIR until the file
# OUTDIR/stop exists. Raw flows stay in the session scratchpad (they can
# contain queried DNS names); evidence gets counts only.
set -uo pipefail
OUT=${1:?outdir}
mkdir -p "$OUT"
pids=()
for p in $(kubectl -n kube-system get pods -l k8s-app=cilium -o jsonpath='{.items[*].metadata.name}'); do
  kubectl -n kube-system exec "$p" -c cilium-agent -- hubble observe --follow --namespace forge-drill -o jsonpb > "$OUT/$p.jsonl" 2> "$OUT/$p.err" &
  pids+=($!)
done
echo "${pids[*]}" > "$OUT/pids"; date -u +%FT%TZ > "$OUT/started"
while [ ! -e "$OUT/stop" ]; do sleep 10; done
kill "${pids[@]}" 2>/dev/null; date -u +%FT%TZ > "$OUT/stopped"
