#!/usr/bin/env bash
# chg-2026-12-20-053 canary + auto-rollback (tsk-2026-12-20-505, heph). Prints status codes and counts only, never a token.
#   chg-2026-12-20-053-canary.sh pre|post <commit-sha-to-revert-on-failure>
# pre : baseline of chat/auth on envoy-gezin (must stay unchanged).  post: reconcile, wait, check ntfy + chat/auth;
# any failed check => git revert of the commit, push (gh-app-push.sh), reconcile, read-back of chat/auth, exit 1.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 2
eval "$(mise env -s bash 2>/dev/null)"
IP=172.16.2.253; D=bluejungle.net
code(){ curl -sS -o /dev/null -m 10 -w '%{http_code}' --resolve "$1:443:$IP" "https://$1$2" "${@:3}" 2>/dev/null || echo 000; }
MODE="${1:?pre|post}"; SHA="${2:-}"
. ~/.config/pka-alert/alert.env 2>/dev/null
TOK=""; [ -n "${ALERT_SH_TOKEN_FILE:-}" ] && [ -r "$ALERT_SH_TOKEN_FILE" ] && TOK=$(grep -m1 -E '^tk_' "$ALERT_SH_TOKEN_FILE" | tr -d ' \r\n')
fails=0
chk(){ if [ "$2" = "$3" ]; then echo "ok   $1 = $2"; else echo "FAIL $1 = $2 (want $3)"; fails=$((fails+1)); fi; }
echo "== $MODE $(date -u +%FT%TZ) =="
echo "chat / = $(code chat.$D /)  auth / = $(code auth.$D /)  (baseline/read-back)"
if [ "$MODE" = pre ]; then exit 0; fi
for i in $(seq 1 30); do
  [ "$(code ntfy.$D /v1/health)" = 200 ] && break; sleep 10
done
chk "ntfy health"            "$(code ntfy.$D /v1/health)" 200
chk "anon read alerts"       "$(code ntfy.$D '/alerts/json?poll=1')" 403
chk "anon publish alerts"    "$(code ntfy.$D /alerts -d x)" 403
chk "bad token read"         "$(code ntfy.$D '/alerts/json?poll=1' -H 'Authorization: Bearer tk_invalidinvalidinvalidinvalid00')" 401
chk "account api closed"     "$(code ntfy.$D /v1/account)" 404
chk "account token closed"   "$(code ntfy.$D /v1/account/token -X POST)" 404
chk "web app off"            "$(code ntfy.$D /app)" 404
o=$(code other.$D /); case $o in 404|000*) echo "ok   other host refused ($o)";; *) echo "FAIL other host $o"; fails=$((fails+1));; esac
if [ -n "$TOK" ]; then
  chk "pka-alert publish pka-team (quiet, prio 1)" "$(code ntfy.$D /pka-team -H "Authorization: Bearer $TOK" -H 'Priority: 1' -H 'Title: chg-053 canary' -d 'canary, no phone subscribes')" 200
  chk "pka-alert cannot read alerts" "$(code ntfy.$D '/alerts/json?poll=1' -H "Authorization: Bearer $TOK")" 403
else echo "note: no pka-alert token readable, auth-positive checks skipped"; fi
c=$(code chat.$D /); a=$(code auth.$D /)
[ "$c" != 000 ] && [ "${c:0:1}" != 5 ] && echo "ok   chat $c" || { echo "FAIL chat $c"; fails=$((fails+1)); }
[ "$a" != 000 ] && [ "${a:0:1}" != 5 ] && echo "ok   auth $a" || { echo "FAIL auth $a"; fails=$((fails+1)); }
echo "failures: $fails"
if [ "$fails" -gt 0 ] && [ -n "$SHA" ]; then
  echo "AUTO-ROLLBACK of $SHA"
  git revert --no-edit "$SHA" >/dev/null && ./hack/ops/gh-app-push.sh "$PWD" push origin main; ./hack/ops/gh-app-push.sh "$PWD" push origin HEAD:refs/heads/deploy
  flux reconcile source git flux-system -n flux-system >/dev/null 2>&1
  flux reconcile ks ntfy -n flux-system >/dev/null 2>&1; flux reconcile ks envoy-gateway-gateways -n flux-system >/dev/null 2>&1
  sleep 40; echo "read-back chat=$(code chat.$D /) auth=$(code auth.$D /)"; exit 1
fi
exit $((fails>0))
