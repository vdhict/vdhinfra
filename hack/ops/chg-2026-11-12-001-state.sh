#!/usr/bin/env bash
# chg-2026-11-12-001 lesstof toetsweek 1: read-only state snapshot (hashes, counts, status only; no file content).
#   hack/ops/chg-2026-11-12-001-state.sh   -> stdout
# Per hermes-profiel-N: sha256 of SOUL.md, config.yaml, plugins/** (gezin, huiswerk, lesstof, ...) and the seed marker
# (.family-ai-seeded, a bundle sha). kennisdienst: /gezond counts, VmHWM/VmRSS vs the cgroup limit.
set -uo pipefail
NS=family-ai
echo "== pods"
kubectl -n "$NS" get pods -o 'custom-columns=N:.metadata.name,NODE:.spec.nodeName,START:.status.startTime,R:.status.containerStatuses[0].restartCount,READY:.status.containerStatuses[0].ready' --no-headers | grep -E '^(kennisdienst|hermes-profiel|gezinsdienst)'
for n in 1 2 3; do
  echo "== hermes-profiel-$n /opt/data code files (sha256  path)"
  kubectl -n "$NS" exec "deploy/hermes-profiel-$n" -c app -- sh -c \
    'cd /opt/data && find config.yaml SOUL.md plugins -type f ! -path "*/__pycache__/*" | LC_ALL=C sort | xargs sha256sum'
  echo "seeded marker sha256: $(kubectl -n "$NS" exec "deploy/hermes-profiel-$n" -c app -- sha256sum /opt/data/.family-ai-seeded | cut -c1-64)"
done
echo "== kennisdienst /gezond"
kubectl -n "$NS" exec deploy/kennisdienst -c app -- python3 -c 'import urllib.request;print(urllib.request.urlopen("http://127.0.0.1:8088/gezond",timeout=20).read().decode())'
echo "== kennisdienst memory (bytes/kB)"
kubectl -n "$NS" exec deploy/kennisdienst -c app -- sh -c 'grep -E "VmHWM|VmRSS" /proc/1/status; echo "cgroup peak $(cat /sys/fs/cgroup/memory.peak) current $(cat /sys/fs/cgroup/memory.current) max $(cat /sys/fs/cgroup/memory.max)"'
echo "== huiswerk-refresh jobs (active)"
kubectl -n "$NS" get jobs -l app.kubernetes.io/name=huiswerk-refresh -o 'custom-columns=N:.metadata.name,ACTIVE:.status.active,OK:.status.succeeded,FAILED:.status.failed' --no-headers
echo "== volsync last sync"
kubectl -n "$NS" get replicationsource -o 'custom-columns=N:.metadata.name,LAST:.status.lastSyncTime,RES:.status.latestMoverStatus.result' --no-headers 2>/dev/null
echo "== origin/main $(git -C "$(dirname "$0")/../.." rev-parse --short=8 origin/main)"
