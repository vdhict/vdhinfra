#!/usr/bin/env bash
# chg-2026-12-15-011 (inc-2026-12-15-038): post-check + automatic rollback for EnvoyPatchPolicy
# network/strip-session-tenant-internal.   Usage: $0 <landing-commit-sha> [--no-rollback]
#   1 policy    status Accepted=True and Programmed=True
#   2 xds       envoy-internal config_dump: the mypka-teamregie vhost has request_headers_to_remove [cookie,
#               authorization]; no other vhost has it; vhost count unchanged (>= the pre-change count given in
#               VHOSTS_BEFORE, default 40)
#   3 authz     GET mypka-teamregie with a dummy cookie -> 302/401 (Authelia still in front; failOpen false)
#   4 others    GET of 3 other internal hosts (HOSTS env, space separated, short names) -> same class as before (not 5xx)
# Any FAIL -> git revert <sha> on main + push (unless --no-rollback). Prints counts/status, never a header value.
set -euo pipefail
SHA="${1:?sha}"; RB=1; [ "${2:-}" = "--no-rollback" ] && RB=0
REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"; fail=0
ok(){ echo "PASS $*"; }; bad(){ echo "FAIL $*"; fail=1; }
st(){ kubectl -n network get envoypatchpolicy strip-session-tenant-internal -o jsonpath="{.status.ancestors[0].conditions[?(@.type==\"$1\")].status}" 2>/dev/null; }
[ "$(st Accepted)" = True ] && [ "$(st Programmed)" = True ] && ok "1 policy" || bad "1 policy accepted=$(st Accepted) programmed=$(st Programmed)"
P="$(kubectl -n network get pod -l gateway.envoyproxy.io/owning-gateway-name=envoy-internal -o jsonpath='{.items[0].metadata.name}')"
kubectl -n network port-forward "pod/$P" 19112:19000 >/dev/null 2>&1 & PF=$!; sleep 3
res="$(curl -s 'http://127.0.0.1:19112/config_dump?resource=dynamic_route_configs' | python3 -I -c '
import json,sys
n=t=o=0
for rc in json.load(sys.stdin)["configs"]:
    c=rc["route_config"]
    if c["name"]!="network/envoy-internal/https": continue
    for vh in c.get("virtual_hosts",[]):
        n+=1; r=vh.get("request_headers_to_remove") or []
        if vh["domains"][0].startswith("mypka-teamregie."): t=int(sorted(x.lower() for x in r)==["authorization","cookie"])
        elif r: o+=1
print(n,t,o)')"; kill "$PF" 2>/dev/null || true
read -r n t o <<<"$res"
[ "$t" = 1 ] && [ "$o" = 0 ] && [ "$n" -ge "${VHOSTS_BEFORE:-40}" ] && ok "2 xds vhosts=$n teamregie=1 others=0" || bad "2 xds vhosts=$n teamregie=$t others=$o"
dom="$(kubectl -n flux-system get secret cluster-secrets -o jsonpath='{.data.SECRET_DOMAIN}' | base64 -d)"
c="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -H 'Cookie: authelia_session=dummy' "https://mypka-teamregie.${dom}/" || true)"
case "$c" in 302|401) ok "3 authz http=$c";; *) bad "3 authz http=$c";; esac
for h in ${HOSTS:-}; do c="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://${h}.${dom}/" || true)"
  case "$c" in 5*|000) bad "4 other $h http=$c";; *) ok "4 other $h http=$c";; esac; done
[ "$fail" = 0 ] && { echo "post-check PASS"; exit 0; }
if [ "$RB" = 1 ]; then wt="${TMPDIR:?}/revert-011-$(date -u +%s)"; git -C "$REPO" fetch -q origin main
  git -C "$REPO" worktree add -q --detach "$wt" origin/main
  git -C "$wt" revert --no-edit "$SHA" && git -C "$wt" push -q origin HEAD:main && echo "ROLLED BACK $SHA"; fi
exit 1
