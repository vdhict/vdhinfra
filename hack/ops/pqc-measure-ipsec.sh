HERE=$(cd "$(dirname "$0")" && pwd)
export PATH=/opt/homebrew/bin:$PATH
cd ~/Code/homelab-migration/vdhinfra && eval "$(mise env -s bash 2>/dev/null)"
PHASE=$1
C=$(kubectl -n pqc-test get pod -o json | python3 -I -c 'import sys,json;d=json.load(sys.stdin)["items"];m={p["spec"]["nodeName"]:(p["metadata"]["name"],p["status"]["podIP"]) for p in d};print(m["vdhclu01node01"][0],m["vdhclu01node02"][0],m["vdhclu01node02"][1])')
set -- $C; CL=$1; SV=$2; SIP=$3
echo "client=$CL server=$SV ip=$SIP phase=$PHASE"
rm -f /tmp/pqc-cap-$PHASE.pcap
( timeout 40 talosctl -n 172.16.2.82 pcap --interface enp89s0 --bpf-filter "$(cat $HERE/pqc-bpf-esp8080.txt)" --duration 20s -o /tmp/pqc-cap-$PHASE.pcap >/dev/null 2>&1 & )
sleep 4
for i in 1 2 3 4 5; do kubectl -n pqc-test exec $CL -- curl -s -m 3 http://$SIP:8080/ | head -c 30; echo; done | sort | uniq -c
sleep 18
/opt/homebrew/bin/python3 -I $HERE/pqc-pcap-count.py /tmp/pqc-cap-$PHASE.pcap
echo "-- iperf3 1 stream 8s"; kubectl -n pqc-test exec $CL -- iperf3 -c $SIP -t 8 -J 2>/dev/null | python3 -I -c 'import sys,json;d=json.load(sys.stdin)["end"];print("Mbit/s sender=%.0f receiver=%.0f retr=%s cpu_local=%.1f%%"%(d["sum_sent"]["bits_per_second"]/1e6,d["sum_received"]["bits_per_second"]/1e6,d["sum_sent"].get("retransmits"),d["cpu_utilization_percent"]["host_total"]))'
echo "-- iperf3 4 streams 8s"; kubectl -n pqc-test exec $CL -- iperf3 -c $SIP -t 8 -P 4 -J 2>/dev/null | python3 -I -c 'import sys,json;d=json.load(sys.stdin)["end"];print("Mbit/s sender=%.0f receiver=%.0f retr=%s"%(d["sum_sent"]["bits_per_second"]/1e6,d["sum_received"]["bits_per_second"]/1e6,d["sum_sent"].get("retransmits")))'
echo "-- ping rtt"; kubectl -n pqc-test exec $CL -- ping -c 20 -i 0.2 -q $SIP | tail -2
echo "-- PMTU (DF) sizes"; for s in 1472 1450 1400; do kubectl -n pqc-test exec $CL -- ping -c 2 -W 2 -M do -s $s -q $SIP 2>&1 | grep -E "packets transmitted|frag" | tr '\n' ' '; echo " (size $s)"; done
kubectl -n pqc-test exec $CL -- ip -o link show eth0 | sed -E 's/.*mtu ([0-9]+).*/pod eth0 mtu \1/'
