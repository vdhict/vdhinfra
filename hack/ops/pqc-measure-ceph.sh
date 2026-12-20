#!/bin/bash
# usage: pqc-measure-ceph.sh <phase> ; needs ns ceph-pqc-test (pqc-ceph-test.yaml) running; measures wire plaintext marker + throughput
HERE=$(cd "$(dirname "$0")" && pwd)
export PATH=/opt/homebrew/bin:$PATH
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"
PHASE=$1; K="kubectl -n ceph-pqc-test exec ceph-client --"
T="kubectl -n rook-ceph exec deploy/rook-ceph-tools --"
PC=/tmp/pqc-cap-ceph-$PHASE.pcap; rm -f $PC
( timeout 60 talosctl -n 172.16.2.82 pcap --interface enp89s0 --bpf-filter "$(cat $HERE/pqc-bpf-ceph.txt)" --duration 25s -o $PC >/dev/null 2>&1 & )
sleep 4
for d in rbd fs; do
  $K sh -c "yes PQC-CEPH-MARKER-PLAINTEXT-0123456789 | head -c 16777216 | dd of=/$d/marker bs=1M oflag=direct 2>&1 | tail -1" | sed "s/^/marker write $d: /"
done
$K sync; sleep 22
python3 -I $HERE/pqc-ceph-pcap-count.py $PC $2
for d in rbd fs; do
  echo "-- dd $d write 512 MiB direct"; $K sh -c "dd if=/dev/zero of=/$d/big bs=1M count=512 oflag=direct 2>&1 | tail -1"
  echo "-- dd $d read 512 MiB direct"; $K sh -c "dd if=/$d/big of=/dev/null bs=1M iflag=direct 2>&1 | tail -1"
  $K rm -f /$d/big
done
echo "-- rados bench (userspace client, 4M x16, 10 s)"
$T rados bench -p ceph-blockpool 10 write -b 4M -t 16 --no-cleanup 2>&1 | grep -E "Bandwidth \(MB/sec\)|Average Latency"
$T rados bench -p ceph-blockpool 10 seq -t 16 2>&1 | grep -E "Bandwidth \(MB/sec\)|Average Latency"
$T rados -p ceph-blockpool cleanup >/dev/null 2>&1
echo "-- health"; $T ceph health
