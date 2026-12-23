#!/usr/bin/env bash
# Offline test for pqc-residual-check.sh and pqc-residual-inventory.py with a fake kubectl (no cluster needed).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
PASS=0; FAILN=0
ok(){ if [ "$2" = "$3" ]; then PASS=$((PASS+1)); echo "ok   $1"; else FAILN=$((FAILN+1)); echo "FAIL $1 (got [$2] want [$3])"; fi; }

# fixtures: 3 nodes, 2 envoy replicas (node1, node2), backends: a (pod), h (hostNetwork), t (BackendTLSPolicy, external IP)
python3 -I - "$T" <<'PY'
import json,sys,os
d=sys.argv[1]
def w(n,items): json.dump({"items":items},open(os.path.join(d,n+".json"),"w"))
nodes=[{"metadata":{"name":"n%d"%i},"status":{"addresses":[{"type":"InternalIP","address":"10.0.0.%d"%i}]}} for i in (1,2,3)]
def pod(ns,n,node,hn=False): return {"metadata":{"namespace":ns,"name":n},"spec":{"nodeName":node,"hostNetwork":hn},"status":{"phase":"Running"}}
pods=[pod("network","envoy-network-x-1","n1"),pod("network","envoy-network-x-2","n2"),pod("app","a-0","n3"),pod("app","h-0","n3",True)]
def route(n,b): return {"metadata":{"namespace":"app","name":n},"spec":{"rules":[{"backendRefs":[{"name":b}]}]}}
def sl(b,ip,pn,node): return {"metadata":{"namespace":"app","labels":{"kubernetes.io/service-name":b}},"endpoints":[{"addresses":[ip],"targetRef":{"kind":"Pod","name":pn} if pn else None,"nodeName":node}]}
w("nodes",nodes); w("pods",pods)
w("httproute",[route("ra","a"),route("rh","h"),route("rt","t")])
w("svc",[{"metadata":{"namespace":"app","name":x}} for x in "aht"])
w("endpointslices",[sl("a","10.42.0.5","a-0","n3"),sl("h","10.0.0.3","h-0","n3"),sl("t","192.168.9.9",None,None)])
w("btp",[{"metadata":{"namespace":"app","name":"t"},"spec":{"targetRefs":[{"name":"t"}]}}])
PY
printf 'app/h\thostnet\n' > "$T/acc.tsv"; : > "$T/none.tsv"
python3 -I "$HERE/pqc-residual-inventory.py" "$T" "$T/acc.tsv" > "$T/o1"; ok "inventory accepted rc" $? 0
grep -q "residual=1 not-accepted=0" "$T/o1"; ok "inventory counts" $? 0
grep -q "crosses-lan=True" "$T/o1"; ok "residual crosses LAN (replicas on n1,n2, backend n3)" $? 0
grep -q "^tls  *app/t" "$T/o1"; ok "BackendTLSPolicy backend is tls" $? 0
python3 -I "$HERE/pqc-residual-inventory.py" "$T" "$T/none.tsv" > "$T/o2"; ok "unaccepted residual fails" $? 1
grep -q NOT-ACCEPTED "$T/o2"; ok "NOT-ACCEPTED shown" $? 0
python3 -I "$HERE/pqc-residual-inventory.py" "$T" >/dev/null 2>&1; ok "usage rc" $? 2

# fake kubectl for the full script (3 nodes, healthy)
cat > "$T/kubectl" <<'K'
#!/usr/bin/env bash
a="$*"; D=$FIX
case "$a" in
 *"get ds cilium"*) echo -n "3/3";;
 *"get pod -l k8s-app=cilium"*) [ "${PODS:-3}" = fail ] && exit 1; for i in $(seq 1 ${PODS:-3}); do echo pod/c$i; done;;
 *"get pod/c"*|*"get pod c"*) echo -n "n${a##*pod/c}" | cut -c1-2;;
 *"cilium-dbg encrypt status"*) echo "Encryption: ${ENC:-IPsec}";;
 *xfrm_stat*) echo "XfrmInStateProtoError ${SPE:-0}";;
 *"ip xfrm state"*) for i in 1 2 3 4; do echo "src 1.1.1.$i dst 2.2.2.$i"; echo "	aead rfc4106(gcm(aes)) 0xSECRETSECRET 128"; done;;
 *"ceph config dump"*) for o in ms_client_mode ms_cluster_mode ms_service_mode ms_mon_client_mode ms_mon_cluster_mode ms_mon_service_mode; do echo "global advanced $o ${CEPH:-secure} *"; done;;
 *"get httproute"*) cat $D/httproute.json;; *"get svc"*) cat $D/svc.json;; *"get endpointslices"*) cat $D/endpointslices.json;;
 *"get pods"*) cat $D/pods.json;; *"get nodes"*) cat $D/nodes.json;; *"get backendtlspolicies"*) cat $D/btp.json;;
 *) echo "unexpected: $a" >&2; exit 9;;
esac
K
chmod +x "$T/kubectl"
run(){ FIX=$T KUBECTL=$T/kubectl PQC_STATE=$T/state.tsv PQC_ACCEPTED=${ACC:-$T/acc.tsv} "$@" bash "$HERE/pqc-residual-check.sh" > "$T/out" 2>&1; }
# the fake pod/node mapping: node name from pod name is not needed for the checks; only counts matter
run env; ok "healthy run rc" $? 0
grep -q "RESULT PASS" "$T/out"; ok "healthy run PASS" $? 0
! grep -q SECRETSECRET "$T/out"; ok "no key material in output" $? 0
ENC=Disabled run env ENC=Disabled; ok "encryption off fails" $? 1
CEPH=crc run env CEPH=crc; ok "ceph crc fails" $? 1
ACC=$T/none.tsv run env; ok "unaccepted residual fails full run" $? 1
SPE=5 run env SPE=5; grep -q "WARN" "$T/out"; ok "xfrm error growth warns (state had 0)" $? 0
SPE=5 run env SPE=5; ok "warn does not fail" $? 0
PODS=fail run env PODS=fail; ok "pod list fetch fails: run fails" $? 1
grep -q "checked 0 of 3 nodes" "$T/out"; ok "pod list fetch fails: names the count" $? 0
PODS=2 run env PODS=2; ok "one node missing from pod list fails" $? 1
echo "passed=$PASS failed=$FAILN"; [ $FAILN = 0 ]
