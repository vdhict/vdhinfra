#!/bin/bash
# usage: pqc-ceph-check.sh snapshot | verify <on|off> | wire ; runs on the Mini (chg-2026-12-20-026).
# snapshot: record not-ready pods, flux, ceph config into /tmp/pqc-ceph-*base*; verify on: exit 0 only when secure-only holds
# and nothing regressed; verify off: the same baseline state is back. Every cluster call has a time limit.
HERE=$(cd "$(dirname "$0")" && pwd)
export PATH=/opt/homebrew/bin:$PATH
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"; export PATH=/opt/homebrew/bin:$PATH
set -o pipefail
TO="timeout 90"
T="$TO kubectl -n rook-ceph exec deploy/rook-ceph-tools --"
KX="$TO kubectl -n ceph-pqc-test exec ceph-client --"
state(){ # Ceph PVC consumers not ready (other agents roll unrelated apps all day), rook-ceph flux objects, node count
  $TO kubectl get pods -A -o json > /tmp/pqc-ceph-pods.json && $TO kubectl get pvc -A -o json > /tmp/pqc-ceph-pvcs.json || return 1
  python3 -I $HERE/pqc-ceph-consumers.py /tmp/pqc-ceph-pods.json /tmp/pqc-ceph-pvcs.json || return 1
  F=$($TO kubectl get ks,hr -A --no-headers) || return 1; [ -n "$F" ] || return 1
  echo "flux-notready: $(echo "$F" | awk '$0 !~ /True/ {n++} END{print n+0}')"
  echo "flux-rook-notready: $(echo "$F" | grep -E 'rook|ceph' | awk '$0 !~ /True/ {n++} END{print n+0}')"
  N=$($TO kubectl get nodes --no-headers) || return 1
  echo "nodes-ready: $(echo "$N" | grep -c ' Ready')"; }
cfg(){ $T ceph config dump 2>/dev/null | grep -E "ms_|rbd_default_map" | awk '{print $1,$3,$4,$5}' | sort; }
case $1 in
snapshot) state > /tmp/pqc-ceph-base.txt.new || { echo "snapshot failed"; exit 1; }
  mv /tmp/pqc-ceph-base.txt.new /tmp/pqc-ceph-base.txt; cfg > /tmp/pqc-ceph-cfg-base.txt
  echo "snapshot: $(wc -l < /tmp/pqc-ceph-base.txt) state lines, $(wc -l < /tmp/pqc-ceph-cfg-base.txt) cfg lines"; exit 0;;
esac
MODE=${2:-on}; EXP=secure; [ $MODE = off ] && EXP=default
RC=0; f(){ echo "FAIL: $*"; RC=1; }
H=$($T ceph health 2>&1 | head -1); [ "$H" = HEALTH_OK ] || f "ceph health: $H"
PG=$($T ceph pg stat 2>&1); echo "$PG" | grep -q "81 pgs: 81 active+clean" || f "pgs: $PG"
[ "$($TO kubectl -n rook-ceph get cephcluster rook-ceph -o jsonpath='{.status.phase}')" = Ready ] || f "cephcluster not Ready"
EN=$($TO kubectl -n rook-ceph get cephcluster rook-ceph -o jsonpath='{.spec.network.connections.encryption.enabled}')
if [ $MODE = on ]; then [ "$EN" = true ] || f "live spec encryption.enabled=$EN"; else [ "$EN" != true ] || f "live spec still encryption.enabled=true"; fi
# every daemon runs with the expected modes (running config, includes the mon-specific ones)
for d in mon.a mon.b mon.c osd.0 osd.1 osd.2 mds.ceph-filesystem-a mds.ceph-filesystem-b; do
  for o in ms_service_mode ms_cluster_mode ms_client_mode ms_mon_service_mode ms_mon_cluster_mode ms_mon_client_mode; do
    v=$($T ceph config show $d $o 2>&1 | head -1)
    if [ $MODE = on ]; then [ "$v" = secure ] || f "$d $o=$v"; else case "$v" in "crc secure"|"secure crc") ;; *) f "$d $o=$v";; esac; fi
  done
done
# the rest of the ceph config database is as before the change (rbd_default_map_options and so on)
if [ $MODE = off ]; then cfg | diff -q - /tmp/pqc-ceph-cfg-base.txt >/dev/null || f "ceph config differs from baseline"
else cfg | grep rbd_default_map | grep -q -E "ms_mode=(secure|prefer-crc)" || f "rbd_default_map_options unexpected: $(cfg | grep rbd_default_map)"; fi  # Rook sets ms_mode=secure itself when encryption is on (measured 2026-12-20)
# kernel clients (rbd, cephfs) work with prefer-crc: existing mounts, then fresh provision + stage + mount + delete
$TO kubectl -n ceph-pqc-test wait --for=condition=Ready pod/ceph-client --timeout=60s >/dev/null 2>&1 || f "test client pod not ready"
for d in rbd fs; do $KX sh -c "dd if=/dev/zero of=/$d/v bs=1M count=32 oflag=direct 2>/dev/null; [ \"\$(stat -c %s /$d/v)\" = 33554432 ] && rm /$d/v" || f "kernel $d io"; done
cat > /tmp/pqc-ceph-fresh.yaml <<'Y'
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: fresh-rbd, namespace: ceph-pqc-test}
spec: {accessModes: [ReadWriteOnce], storageClassName: rook-ceph-block, resources: {requests: {storage: 1Gi}}}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: fresh-fs, namespace: ceph-pqc-test}
spec: {accessModes: [ReadWriteMany], storageClassName: rook-ceph-filesystem, resources: {requests: {storage: 1Gi}}}
---
apiVersion: v1
kind: Pod
metadata: {name: fresh, namespace: ceph-pqc-test}
spec:
  nodeName: vdhclu01node03
  terminationGracePeriodSeconds: 1
  containers:
  - name: c
    image: docker.io/library/alpine:3.21
    command: [sh, -c, "dd if=/dev/zero of=/rbd/f bs=1M count=8 oflag=direct && dd if=/dev/zero of=/fs/f bs=1M count=8 oflag=direct && echo FRESH-OK && sleep 600"]
    volumeMounts: [{name: rbd, mountPath: /rbd}, {name: fs, mountPath: /fs}]
  volumes:
  - {name: rbd, persistentVolumeClaim: {claimName: fresh-rbd}}
  - {name: fs, persistentVolumeClaim: {claimName: fresh-fs}}
Y
$TO kubectl apply -f /tmp/pqc-ceph-fresh.yaml >/dev/null || f "fresh apply"
ok=0; for i in $(seq 1 24); do $TO kubectl -n ceph-pqc-test logs fresh 2>/dev/null | grep -q FRESH-OK && { ok=1; break; }; sleep 5; done
[ $ok = 1 ] || f "fresh rbd+cephfs provision/stage/mount/write failed"
$TO kubectl delete -f /tmp/pqc-ceph-fresh.yaml --wait=true --timeout=120s >/dev/null 2>&1 || f "fresh delete"
# wire: no plaintext marker on the osd.0 host NIC while a marker is written through both kernel clients (on mode)
PC=/tmp/pqc-cap-ceph-verify.pcap; rm -f $PC
timeout 60 talosctl -n 172.16.2.82 pcap --interface enp89s0 --bpf-filter "$(cat $HERE/pqc-bpf-ceph.txt)" --duration 14s -o $PC >/dev/null 2>&1 & CP=$!
sleep 4
for d in rbd fs; do $KX sh -c "yes PQC-CEPH-MARKER-PLAINTEXT-0123456789 | head -c 16777216 | dd of=/$d/marker bs=1M oflag=direct 2>/dev/null; [ \"\$(stat -c %s /$d/marker)\" = 16777216 ]" || f "marker write $d"; done
wait $CP; [ -s $PC ] || f "capture empty"
W=$(python3 -I $HERE/pqc-ceph-pcap-count.py $PC 2>&1); echo "wire: $W"
N=$(echo "$W" | sed -nE 's/.*packets=([0-9]+) .*/\1/p'); [ "${N:-0}" -ge 3000 ] || f "capture too small to count ($N packets)"
if [ $MODE = on ]; then echo "$W" | grep -q "plaintext-marker=0" || f "plaintext marker on the wire"; fi
# estate: Ceph PVC consumers ready as before (up to 10 min), rook flux objects Ready, nodes 6; total flux not-ready reported
for i in $(seq 1 30); do
  state > /tmp/pqc-ceph-now.txt; E=""
  [ -s /tmp/pqc-ceph-now.txt ] || E="state listing failed"
  grep -q '^consumers=[1-9]' /tmp/pqc-ceph-now.txt || E="$E no ceph consumers listed"
  diff <(grep -E '^(consumers=|[a-z0-9-]+/.* NOTREADY)' /tmp/pqc-ceph-base.txt | grep NOTREADY) <(grep NOTREADY /tmp/pqc-ceph-now.txt) >/dev/null || E="$E consumers not ready differ from baseline: $(grep NOTREADY /tmp/pqc-ceph-now.txt | tr '\n' ' ')"
  grep -q '^flux-rook-notready: 0' /tmp/pqc-ceph-now.txt || E="$E $(grep ^flux-rook /tmp/pqc-ceph-now.txt)"
  grep -q '^nodes-ready: 6' /tmp/pqc-ceph-now.txt || E="$E nodes"
  [ -z "$E" ] && break; sleep 20
done
[ -z "$E" ] || f "$E"
echo "estate: $(grep -E '^(consumers|flux|nodes)' /tmp/pqc-ceph-now.txt | tr '\n' ' ') (baseline: $(grep -E '^(consumers|flux|nodes)' /tmp/pqc-ceph-base.txt | tr '\n' ' '))"
echo "verify $MODE rc=$RC"; exit $RC
