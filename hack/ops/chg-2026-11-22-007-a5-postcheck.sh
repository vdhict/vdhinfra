#!/usr/bin/env bash
# chg-2026-11-22-007 A5 / wq-080 check: run BEFORE and AFTER Flux applies the
# removal of the inert HASS_HTTP_TRUSTED_PROXY_1..3 env vars.
# Read-only. Pass = the effective http.trusted_proxies is unchanged and login works.
#   C1 pod Ready, HA /api/config state RUNNING
#   C2 check_config valid
#   C3 effective http config (.storage/http stable): trusted_proxies == ["10.42.0.0/16"],
#      use_x_forwarded_for true, no pending trial
#   C4 login entry via both gateways: GET /auth/providers 200, POST /auth/login_flow 200 step_id=init
#   C5 direct LB without token: /api/ 401
#   C6 count of HASS_HTTP_TRUSTED_PROXY_* env vars in the app container (info: 3 before, 0 after)
# No forged X-Forwarded-For probe: in chg-007 that raised an HA login notification.
set -uo pipefail
cd /Users/sheijden/Code/homelab-migration/vdhinfra
eval "$(mise env -s bash)"
NS=home-automation
HA=http://172.16.2.237:8123
TOKF="$HOME/Code/homelab-migration/config/hasskey"
_auth() { printf 'Authorization: Bearer %s\n' "$(cat "$TOKF")"; }
FAIL=0
ok()  { echo "  PASS $*"; }
bad() { echo "  FAIL $*"; FAIL=1; }
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] a5-postcheck"

POD=$(kubectl -n "$NS" get pods -l app.kubernetes.io/name=home-assistant -o jsonpath='{.items[0].metadata.name}')
ready=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.status.containerStatuses[?(@.name=="app")].ready}')
start=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.status.startTime}')
state=$(curl -fsS -m 10 -H @<(_auth) "$HA/api/config" | jq -r .state 2>/dev/null)
echo "C1 pod=$POD started=$start ready=$ready state=$state"
[ "$ready" = true ] && [ "$state" = RUNNING ] && ok C1 || bad C1

cc=$(curl -fsS -m 120 -H @<(_auth) -X POST "$HA/api/config/core/check_config" | jq -r .result 2>/dev/null)
echo "C2 check_config=$cc"; [ "$cc" = valid ] && ok C2 || bad C2

eff=$(kubectl -n "$NS" exec "$POD" -c app -- python3 -c 'import json;d=json.load(open("/config/.storage/http"))["data"];s=d["stable"];print(json.dumps({"tp":s.get("trusted_proxies"),"xff":s.get("use_x_forwarded_for"),"pending":d.get("pending") is not None,"yaml_migration_done":d.get("yaml_migration_done")}))')
echo "C3 effective=$eff"
[ "$eff" = '{"tp": ["10.42.0.0/16"], "xff": true, "pending": false, "yaml_migration_done": true}' ] && ok C3 || bad C3

for host in $(kubectl -n "$NS" get httproute home-assistant-main home-assistant-kiosk -o jsonpath='{.items[*].spec.hostnames[*]}'); do
  p=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "https://$host/auth/providers")
  lf=$(curl -s -m 10 -H 'Content-Type: application/json' -X POST "https://$host/auth/login_flow" \
        -d "{\"client_id\":\"https://$host/\",\"handler\":[\"homeassistant\",null],\"redirect_uri\":\"https://$host/?auth_callback=1\"}" | jq -r '.step_id // .message // "ERR"' 2>/dev/null)
  echo "C4 host=$host providers=$p login_flow_step=$lf"
  [ "$p" = 200 ] && [ "$lf" = init ] && ok "C4 $host" || bad "C4 $host"
done

d=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$HA/api/")
echo "C5 direct no-token /api/=$d"; [ "$d" = 401 ] && ok C5 || bad C5

n=$(kubectl -n "$NS" get pod "$POD" -o json | jq '[.spec.containers[]|select(.name=="app")|.env[]?|select(.name|startswith("HASS_HTTP_TRUSTED_PROXY"))]|length')
echo "C6 HASS_HTTP_TRUSTED_PROXY_* env in app container: $n (3 before Flux applies wq-080, 0 after)"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] RESULT $([ $FAIL -eq 0 ] && echo PASS || echo FAIL)"
exit $FAIL
