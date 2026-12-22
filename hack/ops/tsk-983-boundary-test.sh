#!/usr/bin/env bash
# Behaviour test of the mypka egress boundary around print3d (tsk-2026-12-20-983), on a throwaway kind cluster with
# Cilium (disableDefaultCNI + helm cilium 1.19.8). Never run against the real cluster: it applies clusterwide policies.
# Studio and printer are two docker containers on the kind network; their IPs replace the real ones in a copy.
# Usage: hack/ops/tsk-983-boundary-test.sh   (KUBECONFIG = the kind cluster, context must start with "kind-")
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"
kubectl config current-context | grep -q '^kind-' || { echo "refusing: not a kind context"; exit 2; }
A=kubernetes/main/apps; W=$(mktemp -d)
BB=busybox:1.37
serve() { docker rm -f "$1" >/dev/null 2>&1; docker run -d --name "$1" --network kind $BB sh -c "for p in $2; do httpd -p \$p -h /tmp; done; echo ok >/tmp/x; sleep 3600" >/dev/null; docker inspect -f '{{.NetworkSettings.Networks.kind.IPAddress}}' "$1"; }
STUDIO=$(serve t983-studio "22 443 11434 11435 8765"); PRINTER=$(serve t983-printer "80 7125"); OTHER=$(serve t983-other "443")
echo "studio=$STUDIO printer=$PRINTER other=$OTHER"
python3 - "$A" "$STUDIO" "$PRINTER" > "$W/policies.yaml" <<'PY'
import sys
a, studio, printer = sys.argv[1:]
out = []
for f in (a + '/mypka/boundary/app/clusterwide-networkpolicy.yaml', a + '/kube-system/cilium/policies/printer-subnet-egress-deny.yaml'):
    s = open(f).read().replace('172.16.7.10/32', printer + '/32').replace('172.16.7.0/28', printer + '/32').replace('172.16.2.200/32', studio + '/32')
    out.append(s)
print('\n---\n'.join(out))
PY
kubectl create ns mypka >/dev/null 2>&1
kubectl apply -f "$W/policies.yaml"
# Worst case tenant: its own CNP allows everything towards these three addresses.
cat <<Y | kubectl apply -f -
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata: {name: tenant-allows-all, namespace: mypka}
spec:
  endpointSelector: {}
  ingress:
    - fromEndpoints: [{}]
  egress:
    - toEndpoints: [{}]
    - toCIDR: [$STUDIO/32, $PRINTER/32, $OTHER/32]
Y
# A "shut" result only counts for a pod that runs and can reach something. Positive control: a server pod in mypka.
die() { echo "FAIL setup: $*"; echo "RESULT FAIL"; docker rm -f t983-studio t983-printer t983-other >/dev/null; rm -rf "$W"; exit 1; }
kubectl -n mypka run p-srv --image=$BB --restart=Never -- sh -c 'httpd -f -p 80 -h /tmp' >/dev/null || die "p-srv not created"
for n in print3d other; do kubectl -n mypka run "p-$n" --image=$BB --labels="app.kubernetes.io/name=$n" --restart=Never -- sleep 3600 >/dev/null || die "p-$n not created"; done
for p in p-srv p-print3d p-other; do
  kubectl -n mypka wait "pod/$p" --for=condition=Ready --timeout=180s >/dev/null || die "$p not Ready"
done
# Positive control for the external host OTHER: a pod outside mypka (no boundary) must reach it, else "shut" is empty.
kubectl -n default delete pod p-ctl --ignore-not-found >/dev/null
kubectl -n default run p-ctl --image=$BB --restart=Never -- sleep 3600 >/dev/null || die "p-ctl not created"
kubectl -n default wait pod/p-ctl --for=condition=Ready --timeout=180s >/dev/null || die "p-ctl not Ready"
sleep 10
SRV=$(kubectl -n mypka get pod p-srv -o jsonpath='{.status.podIP}'); [ -n "$SRV" ] || die "p-srv has no IP"
fail=0
probe() { kubectl -n mypka exec "p-$1" -- sh -c "nc -z -w 3 $2 $3 >/dev/null 2>&1; echo rc=\$?" 2>/dev/null; } # rc=N proves the exec ran
for n in print3d other; do [ "$(probe $n "$SRV" 80)" = rc=0 ] || die "p-$n cannot reach the control server, its shut results would be empty"; echo "ok   control $n -> p-srv:80 open"; done
[ "$(kubectl -n default exec p-ctl -- sh -c "nc -z -w 3 $OTHER 443 >/dev/null 2>&1; echo rc=\$?" 2>/dev/null)" = rc=0 ] || die "OTHER:443 is not reachable from outside mypka"
echo "ok   control default/p-ctl -> other-lan-host:443 open"
t() { # pod ip port expected(open|shut)
  case "$(probe "$1" "$2" "$3")" in rc=0) got=open ;; rc=*) got=shut ;; *) got=exec-failed ;; esac
  if [ $got = "$4" ]; then echo "ok   $1 -> $5:$3 $got"; else echo "FAIL $1 -> $5:$3 $got, want $4"; fail=1; fi; }
t print3d "$STUDIO" 443 open studio
for p in 22 8765 11434 11435; do t print3d "$STUDIO" $p shut studio; done
for p in 22 443 11434; do t other "$STUDIO" $p shut studio; done
t print3d "$PRINTER" 80 open printer; t print3d "$PRINTER" 7125 open printer
t other "$PRINTER" 80 shut printer; t other "$PRINTER" 7125 shut printer
t print3d "$OTHER" 443 shut other-lan-host; t other "$OTHER" 443 shut other-lan-host
docker rm -f t983-studio t983-printer t983-other >/dev/null; rm -rf "$W"
[ $fail = 0 ] && echo "RESULT PASS" || echo "RESULT FAIL"; exit $fail
