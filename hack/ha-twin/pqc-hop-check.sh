#!/usr/bin/env bash
# Proof on the TWIN that Home Assistant works behind the post-quantum hop (tsk-2026-12-20-111). Read-only: two
# port-forwards, plain GETs without credentials, a log count. Run on the Mini with kubectl from mise.
# PASS: same page direct and via the proxy, websocket 101 via the proxy, a request carrying X-Forwarded-For is
# accepted via the proxy (the proxy hop is trusted) and refused direct (control: port-forward source is not), and
# no new reverse-proxy refusal for any pod address in the twin log.
set -uo pipefail
NS=ha-twin
D=${DIRECT_PORT:-18123}; P=${PROXY_PORT:-18124}
T=$(mktemp -d); pids=""
trap 'kill $pids 2>/dev/null; rm -rf "$T"' EXIT
fail=0
ok() { if [ "$1" = 0 ]; then echo "ok   $2"; else echo "FAIL $2"; fail=1; fi; }
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
kubectl -n $NS port-forward svc/ha-twin "$D:8123" >/dev/null 2>&1 & pids="$pids $!"
kubectl -n $NS port-forward deploy/ha-twin-pqc-proxy "$P:8080" >/dev/null 2>&1 & pids="$pids $!"
get() { curl -s -m 10 -o "$1" -w '%{http_code}' "${@:2}"; }
for _ in $(seq 1 30); do [ "$(get /dev/null "http://127.0.0.1:$P/manifest.json")" = 200 ] && break; sleep 1; done
a=$(get "$T/a" "http://127.0.0.1:$D/manifest.json"); b=$(get "$T/b" "http://127.0.0.1:$P/manifest.json")
[ "$a" = 200 ] && [ "$b" = 200 ] && cmp -s "$T/a" "$T/b"; ok $? "same page: direct $a, via proxy $b"
w=$(curl -s -m 5 -o /dev/null -w '%{http_code}' --http1.1 -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
  -H 'Sec-WebSocket-Version: 13' -H "Sec-WebSocket-Key: $(openssl rand -base64 16)" "http://127.0.0.1:$P/api/websocket")
[ "$w" = 101 ]; ok $? "websocket via proxy: $w"
x=$(get /dev/null -H 'X-Forwarded-For: 192.0.2.7' "http://127.0.0.1:$P/manifest.json")
[ "$x" = 200 ]; ok $? "X-Forwarded-For accepted via proxy: $x"
kubectl -n $NS logs deploy/ha-twin -c app --since-time="$since" > "$T/log" 2>/dev/null; ok $? "twin log readable"
n=$(grep -E 'untrusted proxy|not set-up for reverse prox|Invalid IP address in X-Forwarded' "$T/log" | grep -vc '127\.0\.0\.1')
[ "$n" = 0 ]; ok $? "reverse-proxy refusals from a pod address: $n"
c=$(get /dev/null -H 'X-Forwarded-For: 192.0.2.7' "http://127.0.0.1:$D/manifest.json")
[ "$c" = 400 ]; ok $? "control, same header from an untrusted source: $c"
[ $fail = 0 ] && echo "PQC HOP PASS" || echo "PQC HOP FAIL"
exit $fail
