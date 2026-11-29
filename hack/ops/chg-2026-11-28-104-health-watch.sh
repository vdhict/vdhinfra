#!/usr/bin/env bash
# chg-2026-11-28-104 C12: every 5 min until OUTDIR/stop exists: Ceph health,
# live forgejo /api/healthz (read, in-pod curl to localhost), forge-pg ready
# instances. Exits 3 on the first unhealthy sample (stop rule -> teardown).
set -uo pipefail
OUT=${1:?outdir}; mkdir -p "$OUT"; L="$OUT/health.log"
while [ ! -e "$OUT/stop" ]; do
  t=$(date -u +%FT%TZ)
  c=$(kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph health 2>/dev/null | awk '{print $1}')
  h=$(kubectl -n devtools exec deploy/forgejo -c forgejo -- curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/healthz 2>/dev/null)
  r=$(kubectl -n devtools get clusters.postgresql.cnpg.io forge-pg -o jsonpath='{.status.readyInstances}' 2>/dev/null)
  echo "$t ceph=$c live_healthz=$h forge_pg_ready=$r" >> "$L"
  if [ "$c" != HEALTH_OK ] || [ "$h" != 200 ] || [ "$r" != 2 ]; then echo "$t STOP" >> "$L"; exit 3; fi
  for i in $(seq 30); do [ -e "$OUT/stop" ] && break; sleep 10; done
done
