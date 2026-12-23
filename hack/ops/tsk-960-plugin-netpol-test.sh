#!/usr/bin/env bash
# Behaviour test of the plugin-barman-cloud NetworkPolicy (tsk-2026-12-21-960), on a throwaway kind cluster with Cilium
# that already runs cert-manager, the CNPG operator and the plugin in namespace database. Never on the real cluster.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"
kubectl config current-context | grep -q '^kind-' || { echo "refusing: not a kind context"; exit 2; }
BB=busybox:1.37
die() { echo "FAIL setup: $*"; echo "RESULT FAIL"; exit 1; }
kubectl apply -f kubernetes/main/apps/database/barman-cloud/app/networkpolicy.yaml >/dev/null || die "policy not applied"
# A fresh plugin pod proves the probes still pass with the policy in place.
kubectl -n database rollout restart deploy/plugin-barman-cloud >/dev/null
kubectl -n database rollout status deploy/plugin-barman-cloud --timeout=300s >/dev/null || die "plugin not Ready with the policy"
echo "ok   plugin Ready with the policy"
kubectl create ns netpol-probe >/dev/null 2>&1
run() { kubectl -n "$1" run "$2" --image=$BB --labels="app.kubernetes.io/name=$3" --restart=Never -- sleep 3600 >/dev/null || die "$2 not created"
  kubectl -n "$1" wait "pod/$2" --for=condition=Ready --timeout=180s >/dev/null || die "$2 not Ready"; }
run database p-operator cloudnative-pg
run database p-other other
run netpol-probe p-outside cloudnative-pg
sleep 10
IP=$(kubectl -n database get pod -l app.kubernetes.io/name=plugin-barman-cloud -o jsonpath='{.items[0].status.podIP}')
[ -n "$IP" ] || die "no plugin pod IP"
fail=0
t() { # namespace pod expected(open|shut)
  case "$(kubectl -n "$1" exec "$2" -- sh -c "nc -z -w 3 $IP 9090 >/dev/null 2>&1; echo rc=\$?" 2>/dev/null)" in
    rc=0) got=open ;; rc=*) got=shut ;; *) got=exec-failed ;; esac
  if [ $got = "$3" ]; then echo "ok   $1/$2 -> plugin:9090 $got"; else echo "FAIL $1/$2 -> plugin:9090 $got, want $3"; fail=1; fi; }
t database p-operator open
t database p-other shut
t netpol-probe p-outside shut
kubectl -n database delete pod p-operator p-other --wait=false >/dev/null; kubectl delete ns netpol-probe --wait=false >/dev/null
[ $fail = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL"; exit $fail
