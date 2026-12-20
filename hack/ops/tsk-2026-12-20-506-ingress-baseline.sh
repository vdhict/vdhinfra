#!/bin/bash
# Read-only: who connects to which port on each node (conntrack), aggregated by source group. Prints counts only.
# Card tsk-2026-12-20-506, design docs/design/host-firewall-20261220.md section 6 step R2. No cluster write, no talosctl write command.
set -u
cd "$(dirname "$0")/../.." && eval "$(mise env -s bash 2>/dev/null)"
umask 077
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
for n in 81 82 83 84 85 86; do
  ip=172.16.2.$n
  talosctl -n "$ip" read /proc/net/nf_conntrack 2>/dev/null > "$T/ct"
  echo "node .$n entries: $(wc -l < "$T/ct")"
  awk -v ip="$ip" '{p=$3;s="";d="";dp="";for(i=1;i<=NF;i++){if($i~/^src=/&&s==""){s=substr($i,5)} if($i~/^dst=/&&d==""){d=substr($i,5)} if($i~/^dport=/&&dp==""){dp=substr($i,7)}}
    if(d==ip){split(s,a,"."); g=(a[1]=="10")?"pod10.42/16":a[1]"."a[2]"."a[3]".0/24"; print p, dp, g}}' "$T/ct" \
    | sed 's/^6 /tcp /;s/^17 /udp /;s/^1 /icmp /' | sort | uniq -c | sort -rn | head -60
done
