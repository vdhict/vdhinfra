#!/usr/bin/env bash
# chg-2026-11-26-001 / wq-142: canary + readback for CNP observability/prometheus-ingress.
#
#   hack/ops/chg-2026-11-26-001-prom-cnp-check.sh pre
#   hack/ops/chg-2026-11-26-001-prom-cnp-check.sh post <change-time-UTC> [<commit-sha-to-revert-on-FAIL>]
#
# pre : before the push. Readers must get 200 and the unlisted probes ALSO get 200
#       (this proves the finding and that the probes themselves work).
# post: after Flux applied the CNP from main. Readers 200, unlisted probes 000
#       (timeout), control target (alertmanager :9093) still 200 from the same
#       probe pods, no Hubble drops to Prometheus from anything but the probes.
#       With a sha: on FAIL the script reverts that commit on origin/main in a
#       clean worktree, pushes, and reconciles Flux (automatic rollback).
#
# Read-only apart from short-lived probe pods (no SA token, deadline 90 s,
# deleted at the end) and the optional rollback. Prints no secrets.
# Writes one write-once evidence file. Exit 0 PASS, 1 FAIL, 2 INCONCLUSIVE.
set -uo pipefail
MODE="${1:?usage: $0 pre | post <change-time-UTC> [sha]}"
CHANGE_TS="${2:-}"; ROLLBACK_SHA="${3:-}"
[ "$MODE" = pre ] || [ "$MODE" = post ] || { echo "mode must be pre or post" >&2; exit 2; }
[ "$MODE" = pre ] || [ -n "$CHANGE_TS" ] || { echo "post needs the change time" >&2; exit 2; }
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
case "$MODE" in pre) NUM=07;; post) NUM=08;; esac
OUT="$REPO/ops/evidence/chg-2026-11-26-001/$NUM-prom-cnp-$MODE-$STAMP.txt"
[ -e "$OUT" ] && { echo "evidence file exists: $OUT" >&2; exit 2; }
mkdir -p "$(dirname "$OUT")"
eval "$(cd "$REPO" && mise env -s bash 2>/dev/null)" || true
K=kubectl; NS=observability
IMG=docker.io/curlimages/curl:8.17.0@sha256:935d9100e9ba842cdb060de42472c7ca90cfe9a7c96e4dacb55e79e560b3ff40
CNP_PATH=kubernetes/main/apps/observability/kube-prometheus-stack/app/networkpolicy.yaml
fail=0; inconc=0
log() { echo "$(date -u +%H:%M:%SZ) $*" | tee -a "$OUT"; }
bad() { log "FAIL: $*"; fail=1; }
unk() { log "INCONCLUSIVE: $*"; inconc=1; }

log "chg-2026-11-26-001 wq-142 prom-cnp $MODE $STAMP host=$(hostname -s) change_ts=${CHANGE_TS:-n/a}"

# 0. State: CNP on main and in the cluster (post), Prometheus pods Ready.
git -C "$REPO" fetch -q origin 2>/dev/null
onmain=$(git -C "$REPO" cat-file -e "origin/main:$CNP_PATH" 2>/dev/null && echo yes || echo no)
live=$($K -n $NS get cnp prometheus-ingress -o jsonpath='{.status.conditions[?(@.type=="Valid")].status}' 2>/dev/null)
log "cnp on origin/main=$onmain live Valid=${live:-absent}"
if [ "$MODE" = post ]; then
  [ "$onmain" = yes ] && [ "$live" = True ] || bad "CNP not on main or not Valid in the cluster"
else
  [ -z "$live" ] || unk "pre run but the CNP is already live"
fi
PODS=$($K -n $NS get pod -l app.kubernetes.io/name=prometheus,operator.prometheus.io/name=kube-prometheus-stack \
  -o jsonpath='{range .items[*]}{.metadata.name},{.status.podIP},{.spec.nodeName},{.status.containerStatuses[*].ready},{.status.containerStatuses[*].restartCount}{"\n"}{end}')
log "prometheus pods (name,ip,node,ready,restarts):"; echo "$PODS" | sed 's/^/    /' | tee -a "$OUT"
IPS=$(echo "$PODS" | cut -d, -f2 | xargs)
[ "$(echo "$IPS" | wc -w | tr -d ' ')" = 2 ] || unk "expected 2 prometheus pods"
echo "$PODS" | grep -q false && bad "a prometheus container is not Ready"

urls() { for ip in $IPS; do printf 'http://%s:9090/-/ready ' "$ip"; done; printf 'http://prometheus-operated.%s.svc.cluster.local:9090/api/v1/query?query=vector%%281%%29 ' $NS; }
CONTROL="http://kube-prometheus-stack-alertmanager.$NS.svc.cluster.local:9093/-/ready"

# probe <ns> <name-label> <serviceaccount|-> : prints "code code code | control"
probe() {
  local ns=$1 lbl=$2 sa=$3 n cmd sajson=""
  n=wq142-$(echo "$lbl" | tr -cd 'a-z0-9-' | cut -c1-20)-$(date -u +%H%M%S)
  cmd="for u in $(urls); do curl -s -o /dev/null -m 6 -w '%{http_code} ' \"\$u\"; done; printf '| '; curl -s -o /dev/null -m 6 -w '%{http_code}' $CONTROL"
  [ "$sa" = - ] || sajson="\"serviceAccountName\":\"$sa\","
  $K -n "$ns" run "$n" --image="$IMG" --restart=Never --labels="app.kubernetes.io/name=$lbl,app.kubernetes.io/part-of=wq142-probe" \
    --overrides="{\"spec\":{$sajson\"automountServiceAccountToken\":false,\"activeDeadlineSeconds\":90,\"securityContext\":{\"runAsNonRoot\":true,\"runAsUser\":65534,\"seccompProfile\":{\"type\":\"RuntimeDefault\"}},\"containers\":[{\"name\":\"c\",\"image\":\"$IMG\",\"command\":[\"sh\",\"-c\",$(printf '%s' "$cmd" | jq -Rs .)],\"resources\":{\"requests\":{\"cpu\":\"10m\",\"memory\":\"16Mi\"},\"limits\":{\"memory\":\"32Mi\"}},\"securityContext\":{\"allowPrivilegeEscalation\":false,\"readOnlyRootFilesystem\":true,\"capabilities\":{\"drop\":[\"ALL\"]}}}]}}" >/dev/null 2>&1 \
    || { echo "RUN-ERROR"; return; }
  $K -n "$ns" wait --for=jsonpath='{.status.phase}'=Succeeded pod/"$n" --timeout=75s >/dev/null 2>&1
  $K -n "$ns" logs "$n" 2>/dev/null | tr -d '\n'
  $K -n "$ns" delete pod "$n" --wait=false >/dev/null 2>&1
}
want() { # want <label> <result> <expected-prom-code>
  local r=$2 codes ctl; codes=${r%%|*}; ctl=${r##*| }
  log "$1 -> prometheus [$codes] control-am [$ctl] (want prometheus $3, control 200)"
  [ "$ctl" = 200 ] || { unk "$1 control target not 200, probe pod not trusted"; return; }
  for c in $codes; do [ "$c" = "$3" ] || { bad "$1 got $c, want $3"; return; }; done
}

# 1. Known readers (must stay 200 in both modes).
r=$($K -n $NS exec deploy/grafana -c grafana -- sh -c "for u in $(urls); do curl -s -o /dev/null -m 6 -w '%{http_code} ' \"\$u\"; done; printf '| '; curl -s -o /dev/null -m 6 -w '%{http_code}' $CONTROL" 2>/dev/null)
want "R1 grafana pod" "$r" 200
want "R2 observability SA cluster-health" "$(probe $NS wq142-ch cluster-health)" 200
want "R3 observability aiops-morning-summary" "$(probe $NS aiops-morning-summary aiops)" 200
code=$($K get --raw "/api/v1/namespaces/$NS/services/prometheus-operated:9090/proxy/api/v1/query?query=vector%281%29" 2>/dev/null | jq -r .status)
log "R4 kube-apiserver service proxy -> status=$code (want success)"; [ "$code" = success ] || bad "R4 apiserver proxy"
if [ "$MODE" = post ]; then
  t=$($K -n $NS get job -o json 2>/dev/null \
      | jq -r --arg ts "$CHANGE_TS" '[.items[]|select(any(.metadata.ownerReferences[]?; .name=="teamregie-flows-writer"))|select(.status.startTime>$ts)]|sort_by(.status.startTime)|last|"\(.metadata.name) succeeded=\(.status.succeeded//0) failed=\(.status.failed//0)"')
  log "R5 teamregie-flows-writer newest job after change: $t (want succeeded=1)"
  case "$t" in *succeeded=1*) ;; null*|"") unk "R5 no teamregie job ran after the change yet";; *) bad "R5 teamregie writer job";; esac
fi
# 2. Self-scrape: both Prometheus targets and both reloader targets up.
q='up{namespace="observability",pod=~"prometheus-kube-prometheus-stack-.*"}'
up=$($K get --raw "/api/v1/namespaces/$NS/services/prometheus-operated:9090/proxy/api/v1/query?query=$(jq -rn --arg q "$q" '$q|@uri')" 2>/dev/null \
     | jq -r '.data.result[]|"\(.metric.pod)/\(.metric.container)=\(.value[1])"' | sort | xargs)
log "S1 self-scrape up: $up"
n1=$(echo "$up" | tr ' ' '\n' | grep -c '=1$'); n0=$(echo "$up" | tr ' ' '\n' | grep -c '=0$')
[ "$n1" -ge 4 ] && [ "$n0" = 0 ] || bad "S1 self-scrape targets not all up ($n1 up, $n0 down)"

# 3. Unlisted callers.
exp=200; [ "$MODE" = post ] && exp=000
want "N1 observability unlisted pod (default SA)" "$(probe $NS wq142-unlisted -)" $exp
want "N2 default namespace pod" "$(probe default wq142-unlisted -)" $exp

# 4. Hubble: any DROPPED flow to Prometheus in the last 5 min that is not a wq142 probe.
if [ "$MODE" = post ]; then
  for node in $(echo "$PODS" | cut -d, -f3 | sort -u); do
    cp=$($K -n kube-system get pod -l k8s-app=cilium --field-selector spec.nodeName="$node" -o name | head -1)
    d=$($K -n kube-system exec "$cp" -c cilium-agent -- hubble observe --since 5m --verdict DROPPED \
          --to-label app.kubernetes.io/name=prometheus -o json 2>/dev/null \
        | jq -r '"\(.flow.source.namespace//"-")/\((.flow.source.labels//[])|map(select(test("app.kubernetes.io/name=|reserved:")))|join(",")) -> \(.flow.l4.TCP.destination_port)"' \
        | sort | uniq -c)
    other=$(echo "$d" | grep -v 'wq142' | grep -c '[^[:space:]]')
    log "H1 $node drops to prometheus (5m):"; echo "${d:-    none}" | sed 's/^/    /' | tee -a "$OUT"
    [ "$other" = 0 ] || bad "H1 $node: drops from a caller that is not a wq142 probe"
  done
fi

if [ "$fail" = 1 ]; then
  log "RESULT FAIL"
  if [ "$MODE" = post ] && [ -n "$ROLLBACK_SHA" ]; then
    W="$(mktemp -d "${TMPDIR:-/tmp}/wq142-rollback.XXXXXX")/wt"
    if git -C "$REPO" worktree add -q --detach "$W" origin/main \
       && git -C "$W" revert --no-edit "$ROLLBACK_SHA" >/dev/null \
       && git -C "$W" push -q origin HEAD:main; then
      log "ROLLBACK pushed revert of $ROLLBACK_SHA as $(git -C "$W" rev-parse --short HEAD)"
      flux -n flux-system reconcile source git flux-system >/dev/null 2>&1
      flux -n flux-system reconcile kustomization kube-prometheus-stack >/dev/null 2>&1
      sleep 20
      log "ROLLBACK cnp after revert: $($K -n $NS get cnp prometheus-ingress -o name 2>&1 | tail -1)"
    else
      log "ROLLBACK FAILED, revert by hand: git revert $ROLLBACK_SHA && git push"
    fi
  fi
  exit 1
fi
[ "$inconc" = 1 ] && { log "RESULT INCONCLUSIVE"; exit 2; }
log "RESULT PASS"; exit 0
