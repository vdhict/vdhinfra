#!/usr/bin/env bash
# tsk-2026-12-15-107 synthetic proof of the p3 cloud guard Loki rules, local, no cluster, no kubectl.
# Needs a REAL Loki binary: LOKI_BIN=/path/to/loki-darwin-arm64 (grafana/loki release; not installed system-wide).
# Without it the script exits 2 and proves nothing. It reads the two exprs straight from loki-rules.yaml,
# starts a throwaway single-binary Loki (auth on, one tenant per case, temp dir), pushes fake lines in the
# format of hubble-baseline.sh / the router, and runs each expr as an instant query: a non-empty result = fires.
# Status: written 2026-12-21 WITHOUT a Loki binary to run it on (download was refused), so it is UNTESTED.
set -u
here=$(cd "$(dirname "$0")/../.." && pwd)
RULES=$here/kubernetes/main/apps/observability/loki/app/loki-rules.yaml
LOKI_BIN=${LOKI_BIN:-}
[ -x "$LOKI_BIN" ] || { echo "NOT PROVEN: set LOKI_BIN to a real loki binary"; exit 2; }
LP=; T=$(mktemp -d); PORT=; trap 'kill $LP 2>/dev/null; rm -rf "$T"' EXIT
EXPRS=$(python3 - "$RULES" <<'PY'
import sys,yaml,json
cm=yaml.safe_load(open(sys.argv[1])); g=yaml.safe_load(cm["data"]["family-cloud.yaml"])
r={x["alert"]:x["expr"] for grp in g["groups"] for x in grp["rules"]}
print(json.dumps({k:r[k] for k in ("FamilyP3CloudFlowWithoutAttemptLine","FamilyP3CloudGuardBlind")}))
PY
) || { echo "cannot read rules"; exit 2; }
cat >"$T/c.yaml" <<C
auth_enabled: true
server: {http_listen_port: 0, grpc_listen_port: 0}
common: {path_prefix: $T, replication_factor: 1, ring: {kvstore: {store: inmemory}}, storage: {filesystem: {chunks_directory: $T/c, rules_directory: $T/r}}}
schema_config: {configs: [{from: "2020-01-01", store: tsdb, object_store: filesystem, schema: v13, index: {prefix: i_, period: 24h}}]}
limits_config: {allow_structured_metadata: true}
analytics: {reporting_enabled: false}
C
"$LOKI_BIN" -config.file="$T/c.yaml" >"$T/loki.log" 2>&1 & LP=$!
# Port 0: the OS hands Loki a free port at bind time (no pick-then-use race); read it back from Loki's own log.
for _ in $(seq 1 40); do
  PORT=$(sed -n 's/.*server listening on addresses.*http=[^ ]*:\([0-9][0-9]*\).*/\1/p' "$T/loki.log" | head -1)
  [ -n "$PORT" ] && curl -sf localhost:$PORT/ready >/dev/null && break; sleep 1
done
[ -n "$PORT" ] && curl -sf localhost:$PORT/ready >/dev/null || { echo "Loki did not start (see not kept log)"; exit 2; }
now() { python3 -c 'import time;import random;print(int((time.time()-60-random.random())*1e9))'; }
push() { # tenant labels-json line
  python3 -I - "$1" "$2" "$3" "$(now)" <<'PY' | curl -sf -H "X-Scope-OrgID: $1" -H 'Content-Type: application/json' --data-binary @- localhost:$PORT/loki/api/v1/push
import sys,json
print(json.dumps({"streams":[{"stream":json.loads(sys.argv[2]),"values":[[sys.argv[4],sys.argv[3]]]}]}))
PY
}
HB='{"namespace":"observability","pod":"hubble-baseline-x"}'
RT='{"namespace":"family-ai","pod":"hermes-profiel-3-abc"}'
flow() { echo "{\"kind\":\"hubble-baseline\",\"src_ns\":\"family-ai\",\"src_wl\":\"$1\",\"dst_ns\":\"$2\",\"dst_wl\":\"$3\",\"proto\":\"TCP\",\"port\":\"443\",\"dir\":\"EGRESS\",\"verdict\":\"FORWARDED\",\"n\":3}"; }
run() { echo '{"kind":"hubble-baseline-run","flows":900,"tuples":40,"nodes":6,"lost":0}'; }
fires() { # tenant exprname -> prints FIRES|quiet
  local r; r=$(curl -s -G -H "X-Scope-OrgID: $1" --data-urlencode "query=$(echo "$EXPRS" | python3 -c "import json,sys;print(json.load(sys.stdin)['$2'])")" localhost:$PORT/loki/api/v1/query | python3 -c 'import json,sys;d=json.load(sys.stdin);print("ERR" if d.get("status")!="success" else ("FIRES" if d["data"]["result"] else "quiet"))')
  echo "$r"
}
fail=0
check() { printf '%-62s want %-5s got %s\n' "$1" "$2" "$3"; [ "$2" = "$3" ] || fail=1; }
# FlowWithoutAttemptLine
push forbidden "$HB" "$(flow hermes-profiel-3 reserved world)"
check "flow: p3 -> world:443, no attempt line" FIRES "$(fires forbidden FamilyP3CloudFlowWithoutAttemptLine)"
push normal "$HB" "$(flow hermes-profiel-3 kube-system coredns)"
check "flow: p3 -> in-cluster (normal traffic)" quiet "$(fires normal FamilyP3CloudFlowWithoutAttemptLine)"
push otherprof "$HB" "$(flow hermes-profiel-2 reserved world)"
check "flow: p2 -> world:443 (other profile, out of scope)" quiet "$(fires otherprof FamilyP3CloudFlowWithoutAttemptLine)"
push allowed "$HB" "$(flow hermes-profiel-3 reserved world)"
push allowed "$RT" "cloud_attempt=ok profile=p3 model=x"
check "flow: p3 -> world:443 WITH router cloud_attempt line" quiet "$(fires allowed FamilyP3CloudFlowWithoutAttemptLine)"
# Blind alert
check "blind: no hubble-baseline data at all" FIRES "$(fires nodata FamilyP3CloudGuardBlind)"
push two "$HB" "$(run)"; push two "$HB" "$(run)"
check "blind: only 2 complete runs" FIRES "$(fires two FamilyP3CloudGuardBlind)"
for _ in 1 2 3; do push three "$HB" "$(run)"; done
check "blind: 3 complete runs (6 nodes)" quiet "$(fires three FamilyP3CloudGuardBlind)"
[ $fail = 0 ] && echo "ALL CASES AS EXPECTED" || echo "MISMATCH"
exit $fail
