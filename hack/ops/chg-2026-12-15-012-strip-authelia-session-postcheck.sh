#!/usr/bin/env bash
# chg-2026-12-15-012 (inc-2026-12-15-038 A3): post-check + automatic rollback.
#   $0 canary|gateway <landing-commit-sha> [--no-rollback]
# Requests go to the envoy-internal LoadBalancer IP with --connect-to (no DNS wait). Dummy cookies only; the echo
# answers present/absent for authelia_session, never a value. Prints counts/status only.
#   1 policies    the phase's EnvoyExtensionPolicies Accepted (+ the keep override; gateway phase: + security/authelia-keep-session)
#   2 order       config_dump of every envoy-internal pod: in the https listener, envoy.filters.http.ext_authz comes
#                 BEFORE the lua filter (Authelia sees the cookie first)
#   3 strip       cookie-selftest with "authelia_session=dummy; selftest=abc" -> "authelia_session=absent selftest=abc";
#                 the same split over two Cookie headers -> same
#   4 keep        cookie-selftest-keep with the same cookies -> "authelia_session=present selftest=abc"
#   5 portal      gateway phase: auth.<domain>/api/health 200; the authelia route's Lua is not the strip script
#   6 others      teamregie with a dummy session -> 302/401 (ext_authz still in front); HOSTS (>= 3) not 5xx/000
# Any FAIL -> git revert <sha> on main + push (unless --no-rollback). No rm (AGR-121).
set -euo pipefail
PHASE="${1:?canary|gateway}"; SHA="${2:?sha}"; RB=1; [ "${3:-}" = "--no-rollback" ] && RB=0
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"; fail=0
ok(){ echo "PASS $*"; }; bad(){ echo "FAIL $*"; fail=1; }
dom="$(kubectl -n flux-system get secret cluster-secrets -o jsonpath='{.data.SECRET_DOMAIN}' | base64 -d)"
LB="$(kubectl -n network get svc -l gateway.envoyproxy.io/owning-gateway-name=envoy-internal -o jsonpath='{.items[0].status.loadBalancer.ingress[0].ip}')"
get(){ curl -s --max-time 15 --connect-to "$1.${dom}:443:${LB}:443" "${@:2}" "https://$1.${dom}/"; }
code(){ curl -s -o /dev/null -w '%{http_code}' --max-time 15 --connect-to "$1.${dom}:443:${LB}:443" "${@:2}" "https://$1.${dom}/" || true; }

acc(){ kubectl -n "$1" get envoyextensionpolicy "$2" -o jsonpath='{.status.ancestors[0].conditions[?(@.type=="Accepted")].status}' 2>/dev/null; }
pols="gateway-selftest/keep-session"
[ "$PHASE" = canary ] && pols="$pols gateway-selftest/strip-authelia-session-canary"
[ "$PHASE" = gateway ] && pols="$pols network/strip-authelia-session-internal security/authelia-keep-session"
for p in $pols; do [ "$(acc "${p%/*}" "${p#*/}")" = True ] && ok "1 policy $p" || bad "1 policy $p accepted=$(acc "${p%/*}" "${p#*/}")"; done

sleep 5
for P in $(kubectl -n network get pod -l gateway.envoyproxy.io/owning-gateway-name=envoy-internal -o jsonpath='{.items[*].metadata.name}'); do
  kubectl -n network port-forward "pod/$P" 19114:19000 >/dev/null 2>&1 & PF=$!; sleep 3
  r="$(curl -s 'http://127.0.0.1:19114/config_dump?resource=dynamic_listeners' | python3 -I -c '
import json,sys
best="none"
for l in json.load(sys.stdin)["configs"]:
    for fc in ((l.get("active_state") or {}).get("listener") or {}).get("filter_chains") or []:
        for f in fc.get("filters") or []:
            hf=[x["name"] for x in (f.get("typed_config") or {}).get("http_filters") or []]
            ea=[i for i,n in enumerate(hf) if n.startswith("envoy.filters.http.ext_authz")]
            lu=[i for i,n in enumerate(hf) if n.startswith("envoy.filters.http.lua")]
            if lu: best = "ok" if ea and max(ea) < min(lu) else "bad"
            if best=="bad": print(best); sys.exit()
print(best)')"
  kill "$PF" 2>/dev/null || true; wait "$PF" 2>/dev/null || true
  [ "$r" = ok ] && ok "2 order ext_authz<lua on $P" || bad "2 order $r on $P"
done

C='authelia_session=dummy; selftest=abc'
a="$(get cookie-selftest -H "Cookie: $C")"; [ "$a" = "authelia_session=absent selftest=abc" ] && ok "3 strip" || bad "3 strip got [$a]"
a="$(get cookie-selftest -H 'Cookie: selftest=abc' -H 'Cookie: authelia_session=dummy' --http2)"; [ "$a" = "authelia_session=absent selftest=abc" ] && ok "3 strip two headers" || bad "3 strip two headers got [$a]"
a="$(get cookie-selftest-keep -H "Cookie: $C")"; [ "$a" = "authelia_session=present selftest=abc" ] && ok "4 keep" || bad "4 keep got [$a]"

if [ "$PHASE" = gateway ]; then
  c="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 --connect-to "auth.${dom}:443:${LB}:443" "https://auth.${dom}/api/health" || true)"
  [ "$c" = 200 ] && ok "5 portal health" || bad "5 portal health http=$c"
  P="$(kubectl -n network get pod -l gateway.envoyproxy.io/owning-gateway-name=envoy-internal -o jsonpath='{.items[0].metadata.name}')"
  kubectl -n network port-forward "pod/$P" 19115:19000 >/dev/null 2>&1 & PF=$!; sleep 3
  r="$(curl -s 'http://127.0.0.1:19115/config_dump?resource=dynamic_route_configs' | python3 -I -c '
import json,sys
d=sys.argv[1]; hit=0; seen=0
for rc in json.load(sys.stdin)["configs"]:
    for vh in rc["route_config"].get("virtual_hosts",[]):
        if vh["domains"][0] != "auth."+d: continue
        for r in vh.get("routes",[]):
            seen+=1; hit+= "authelia_session" in json.dumps(r.get("typed_per_filter_config",{}))
print(seen, hit)' "$dom")"; kill "$PF" 2>/dev/null || true; wait "$PF" 2>/dev/null || true
  read -r seen hit <<<"$r"; [ "${seen:-0}" -ge 1 ] && [ "$hit" = 0 ] && ok "5 portal route has no strip script ($seen routes)" || bad "5 portal routes=$seen strip=$hit"
fi

c="$(code mypka-teamregie -H 'Cookie: authelia_session=dummy')"; case "$c" in 302|401) ok "6 teamregie authz http=$c";; *) bad "6 teamregie http=$c";; esac
n=0; for h in ${HOSTS:-}; do n=$((n+1)); c="$(code "$h")"; case "$c" in 5*|000) bad "6 other $h http=$c";; *) ok "6 other $h http=$c";; esac; done
[ "$n" -ge 3 ] || bad "6 HOSTS needs >= 3 hosts (got $n)"

[ "$fail" = 0 ] && { echo "post-check $PHASE PASS"; exit 0; }
if [ "$RB" = 1 ]; then wt="${TMPDIR:?}/revert-012-$(date -u +%s)"; git -C "$REPO" fetch -q origin main
  git -C "$REPO" worktree add -q --detach "$wt" origin/main
  git -C "$wt" revert --no-edit "$SHA" && git -C "$wt" push -q origin HEAD:main && echo "ROLLED BACK $SHA"; fi
exit 1
