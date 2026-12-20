#!/bin/bash
# usage: netprobe.sh <tag>   runs two one-off pods in mypka (print3d-labelled and unlabelled) that try TCP 172.16.7.10:7125
set -u
TAG=$1
for LBL in print3d other; do
cat <<JSON | kubectl -n mypka apply -f - >/dev/null
{"apiVersion":"v1","kind":"Pod","metadata":{"name":"print3d-probe-$LBL-$TAG","labels":{"app.kubernetes.io/name":"$LBL","vdhinfra.io/change":"chg-2026-12-20-020"}},
 "spec":{"restartPolicy":"Never","automountServiceAccountToken":false,"imagePullSecrets":[{"name":"cluster-wires-pull-v8"}],
 "securityContext":{"runAsNonRoot":true,"runAsUser":10001,"runAsGroup":10001,"seccompProfile":{"type":"RuntimeDefault"}},
 "containers":[{"name":"p","image":"forge.bluejungle.net/wires-publisher/print3d@sha256:d43769d966aaeb46fe0de8b6120b2d510fc226fed91695fd099815da81f6c363",
 "command":["/usr/bin/python3","-c","import socket\ns=socket.socket();s.settimeout(6)\nr=s.connect_ex(('172.16.7.10',7125))\nprint('connect_ex',r)"],
 "securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}},"resources":{"requests":{"cpu":"50m","memory":"64Mi"},"limits":{"memory":"128Mi"}}}]}}
JSON
done
sleep 40
for LBL in print3d other; do echo "$LBL: $(kubectl -n mypka logs print3d-probe-$LBL-$TAG 2>&1 | tail -1) phase=$(kubectl -n mypka get pod print3d-probe-$LBL-$TAG -o jsonpath='{.status.phase}')"; done
kubectl -n mypka delete pod print3d-probe-print3d-$TAG print3d-probe-other-$TAG --wait=false >/dev/null 2>&1
