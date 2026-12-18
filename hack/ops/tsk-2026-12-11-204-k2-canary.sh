#!/usr/bin/env bash
# tsk-2026-12-11-204 K2 canary (Argus r13): squid child allowlist + web-extract caller binding.
# Run AFTER Flux has reconciled the K2 commit from main (family-ai-web, family-ai-network-policies,
# teamtest hermes). Read-only probes; synthetic URLs only; no family data, no secrets printed.
# Exit 0 = all PASS. Any FAIL -> exit 1; the caller reverts the K2 commit (git revert + flux reconcile).
set -uo pipefail
NS=family-ai
fail=0
SINCE="${K2_SINCE:-$(date -u +%Y-%m-%dT%H:%M:%S)}"   # squid logs UTC (+0000)
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; fail=1; }

# 1. squid ports directly (from the web-extract pod, the only real caller of 3131..3136)
probe_squid() { # port url -> HTTP status of the CONNECT/GET (403 = squid deny)
  kubectl -n "$NS" exec deploy/web-extract -- env PYTHONDONTWRITEBYTECODE=1 python -c '
import sys, urllib.request, urllib.error
port, url = sys.argv[1], sys.argv[2]
p = "http://egress-proxy.family-ai.svc.cluster.local:" + port
o = urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p}))
try:
    print(o.open(urllib.request.Request(url, headers={"User-Agent": "k2-canary"}), timeout=20).status)
except urllib.error.HTTPError as e:
    print(e.code)
except OSError as e:
    print("403" if "403" in str(e) else "ERR")
' "$1" "$2"
}
want() { # port url expected
  got=$(probe_squid "$1" "$2"); [ "$got" = "$3" ] && ok "squid $1 $2 -> $got" || bad "squid $1 $2 -> $got (want $3)"; }
want 3136 https://wikikids.nl/Vulkaan 200
want 3136 https://nl.wikipedia.org/wiki/Vulkaan 200
want 3136 https://example.com/ 403
want 3136 https://en.wikipedia.org/ 403
want 3136 http://nl.wikipedia.org/ 403
want 3133 https://example.com/ 403
want 3132 https://example.com/ 403
want 3131 https://example.com/ 200      # adult profile unchanged
want 3134 https://example.com/ 200      # adult profile unchanged
want 3135 https://example.com/ 200      # owner test profile unchanged
want 3135 http://172.16.2.1/ 403        # private deny unchanged (Argus C10)

# 2. caller binding (CNP web-extract-ingress): a child pod cannot claim another profile's port
scrape() { # deploy bearer url -> HTTP status of web-extract's answer
  kubectl -n "$NS" exec "deploy/$1" -c app -- env PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys, json, urllib.request, urllib.error
bearer, url = sys.argv[1], sys.argv[2]
req = urllib.request.Request("http://web-extract.family-ai.svc.cluster.local:8080/v2/scrape",
    data=json.dumps({"url": url, "formats": ["markdown"]}).encode(), method="POST",
    headers={"Authorization": "Bearer " + bearer, "Content-Type": "application/json"})
o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    r = o.open(req, timeout=60); print(r.status, json.load(r).get("success"))
except urllib.error.HTTPError as e:
    print(e.code, "-")
' "$2" "$3"
}
wants() { got=$(scrape "$1" "$2" "$3"); case "$got" in $4) ok "$1 as $2 $3 -> $got";; *) bad "$1 as $2 $3 -> $got (want $4)";; esac; }
wants hermes-profiel-test-kind profiel-test-kind https://wikikids.nl/Vulkaan "200 True"
wants hermes-profiel-test-kind profiel-test-kind https://example.com/ "502 -"     # squid 403 -> web-extract 502, no content
wants hermes-profiel-test-kind profiel-1 https://example.com/ "403 -"           # Cilium L7 deny
wants hermes-profiel-test-kind profiel-test https://example.com/ "403 -"
wants hermes-profiel-test profiel-test https://example.com/ "200 True"           # adult path unchanged
wants hermes-profiel-1 profiel-1 https://example.com/ "200 True"                 # adult path unchanged (C1 In-list)
wants hermes-profiel-4 profiel-4 https://example.com/ "200 True"                 # adult path unchanged (C1 In-list)

# 3. squid log (Argus C2): lines from local port 3136 (field 5, %>lp) since this canary started.
#    Counts per status only, no URLs. 0 lines = FAIL (the child port was never seen in the log).
counts=$(kubectl -n "$NS" exec deploy/egress-proxy -- awk -v since="$SINCE" \
  '$5=="3136" && substr($1,1,19)>=since {print $4}' /var/log/squid/access.log | sort | uniq -c)
echo "squid log port 3136 since $SINCE (count status):"; echo "$counts"
n=$(printf '%s\n' "$counts" | awk '{s+=$1} END{print s+0}')
ok200=$(printf '%s\n' "$counts" | awk '$2=="200"{s+=$1} END{print s+0}')
ok403=$(printf '%s\n' "$counts" | awk '$2=="403"{s+=$1} END{print s+0}')
[ "$n" -gt 0 ] && [ "$ok200" -gt 0 ] && [ "$ok403" -gt 0 ] \
  && ok "squid log: $n test-kind lines on port 3136 (200=$ok200 403=$ok403)" \
  || bad "squid log: test-kind lines on port 3136 total=$n 200=$ok200 403=$ok403 (want >0 each)"

[ "$fail" = 0 ] && echo "K2 CANARY GREEN" || { echo "K2 CANARY RED"; exit 1; }
