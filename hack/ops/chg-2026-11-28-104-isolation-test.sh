#!/usr/bin/env bash
# chg-2026-11-28-104 C7: isolation test with three probe pods (forgejo, cnpg,
# volsync labels) BEFORE any drill workload exists. Every forbidden target
# must fail; the allowed controls must succeed, else the probe is broken and
# the test FAILS. Prints one line per probe; exit 0 only if all as expected.
# Deletes only its own three probe pods (literal names).
set -uo pipefail
NS=forge-drill
DIR=$(cd "$(dirname "$0")" && pwd)/chg-2026-11-28-104
kubectl get ns "$NS" -o jsonpath='{.metadata.labels.vdh\.drill/chg}' | grep -qx chg-2026-11-28-104 || { echo "refuse: ns label"; exit 2; }
kubectl apply -f "$DIR/06-isolation-pods.yaml" >/dev/null
kubectl -n "$NS" wait --for=condition=Ready pod/iso-forgejo pod/iso-pg pod/iso-mover --timeout=180s >/dev/null || { echo "probe pods not Ready"; exit 1; }
sleep 5   # policy regeneration on the new endpoints
fail=0
tcp() {  # pod host port expect(open|blocked) label
  if kubectl -n "$NS" exec "$1" -- nc -z -w 4 "$2" "$3" >/dev/null 2>&1; then got=open; else got=blocked; fi
  [ "$got" = "$4" ] && r=PASS || { r=FAIL; fail=1; }
  echo "$r $1 tcp $5 expect=$4 got=$got"
}
dns() {  # pod name expect(resolves|fails) label
  if kubectl -n "$NS" exec "$1" -- nslookup "$2" >/dev/null 2>&1; then got=resolves; else got=fails; fi
  [ "$got" = "$3" ] && r=PASS || { r=FAIL; fail=1; }
  echo "$r $1 dns $4 expect=$3 got=$got"
}
for p in iso-forgejo iso-pg iso-mover; do
  dns "$p" kubernetes.default.svc.cluster.local resolves "control:cluster-name"
  dns "$p" minio.storage.svc.cluster.local resolves "control:minio-name"
  dns "$p" example.org fails "external-name"
  tcp "$p" forgejo-http.devtools.svc.cluster.local 3000 blocked "live-forge-http"
  tcp "$p" forge-pg-rw.devtools.svc.cluster.local 5432 blocked "live-forge-pg"
  tcp "$p" 172.16.2.248 22 blocked "live-forge-ssh-lb"
  tcp "$p" 172.16.2.251 443 blocked "envoy-forge-lb"
  tcp "$p" 172.16.2.241 443 blocked "envoy-internal-lb(auth host)"
  tcp "$p" 172.16.2.246 2049 blocked "nas-nfs"
  tcp "$p" 172.16.2.246 5001 blocked "nas-dsm"
  tcp "$p" 172.16.2.1 443 blocked "udm"
  tcp "$p" 1.1.1.1 443 blocked "internet"
  tcp "$p" 172.16.2.81 10250 blocked "worker-kubelet"
done
tcp iso-forgejo minio.storage.svc.cluster.local 9000 blocked "minio"
tcp iso-forgejo kubernetes.default.svc.cluster.local 443 blocked "apiserver"
tcp iso-pg minio.storage.svc.cluster.local 9000 open "control:minio"
tcp iso-pg kubernetes.default.svc.cluster.local 443 open "control:apiserver"
tcp iso-mover minio.storage.svc.cluster.local 9000 open "control:minio"
tcp iso-mover kubernetes.default.svc.cluster.local 443 blocked "apiserver"
kubectl -n "$NS" delete pod iso-forgejo iso-pg iso-mover --wait=true >/dev/null
echo "ISOLATION $( [ $fail -eq 0 ] && echo PASS || echo FAIL )"
exit $fail
