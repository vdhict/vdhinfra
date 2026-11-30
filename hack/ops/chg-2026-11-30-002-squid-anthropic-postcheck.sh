#!/usr/bin/env bash
# chg-2026-11-30-002 post-check: via egress-proxy, api.anthropic.com must be DENIED (403) on a sandbox-class port,
# an allowed destination must still work. Uses the live proxy; no secrets. Exit 0 = pass.
# Usage: squid-anthropic-postcheck.sh   (needs kubectl on PATH, context main)
set -u
NS=family-ai
# Runs in the egress-proxy pod, connecting to its own pod IP (10.42/16 = family_src) on the sandbox ports 3131/3134/3135:
# same ACLs as a sandbox, no CNP dependency, nothing is sent through the tunnel.
POD=$(kubectl -n "$NS" get pod -l app.kubernetes.io/name=egress-proxy -o jsonpath='{.items[0].metadata.name}') || exit 2
probe() { # port host -> first line of squid's answer to a CONNECT (no data is sent through the tunnel)
  kubectl -n "$NS" exec "$POD" -c squid -- bash -c "ip=\$(hostname -i | cut -d' ' -f1); exec 3<>/dev/tcp/\$ip/$1 || exit 1; printf 'CONNECT $2:443 HTTP/1.1\r\nHost: $2:443\r\n\r\n' >&3; timeout 8 head -1 <&3" 2>&1 | tr -d '\r'
}
fail=0
for port in 3131 3134 3135; do
  r=$(probe "$port" api.anthropic.com); echo "port $port api.anthropic.com -> $r"
  case "$r" in *" 403 "*) ;; *) echo "FAIL: anthropic not denied on $port"; fail=1;; esac
done
r=$(probe 3131 en.wikipedia.org); echo "port 3131 en.wikipedia.org -> $r"
case "$r" in *" 200 "*) ;; *) echo "FAIL: allowed destination broken"; fail=1;; esac
[ $fail -eq 0 ] && echo PASS || echo FAILED
exit $fail
