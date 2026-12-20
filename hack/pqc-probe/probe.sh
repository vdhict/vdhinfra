#!/bin/bash
# MANUAL ONE-SHOT probe (the 2026-12-03 evidence). The weekly job is pqc_probe.py, see README.md.
# usage: probe.sh endpoints.tsv  -> name|host:port|tcp|default-offer group|pq-only result
f="$1"
grep -vE '^#|^$' "$f" | while IFS=$'\t' read -r name host port sni expect note; do
  if nc -z -G 3 "$host" "$port" 2>/dev/null; then tcp=open; else tcp=closed; fi
  sn=(); [ "$sni" != "-" ] && sn=(-servername "$sni")
  d=$(echo | perl -e 'alarm 8; exec @ARGV' openssl s_client -connect "$host:$port" "${sn[@]}" 2>&1)
  g=$(echo "$d" | grep -E 'Negotiated TLS1.3 group|Peer Temp Key|^ *Protocol *:' | sed 's/^ *//' | tr '\n' ';')
  q=$(echo | perl -e 'alarm 8; exec @ARGV' openssl s_client -groups X25519MLKEM768 -connect "$host:$port" "${sn[@]}" 2>&1 | grep -E 'Negotiated TLS1.3 group|alert|handshake failure|no peer|errno' | head -1 | sed 's/^ *//')
  echo "$name|$host:$port|$tcp|$g|pq-only: ${q:-none}"
done
