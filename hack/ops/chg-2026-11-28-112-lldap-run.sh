#!/usr/bin/env bash
# chg-2026-11-28-112: run hack/ops/chg-2026-11-28-112-lldap-users.py <mode...> through a short-lived lldap port-forward.
#   chg-2026-11-28-112-lldap-run.sh <evidence-file> <mode> [mode...]
#   modes: dry | apply-groups | apply-users [owner YES] | verify | rollback
# The lldap admin credential goes only into the python process env. Evidence is write-once.
set -uo pipefail
EV="${1:?evidence file}"; shift
[ ! -e "$EV" ] || { echo "evidence $EV exists" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HOME/Code/pka-wires/_toolchains/open-webui-0.11.4-test/.venv/bin/python3"
PORT=$((20000 + RANDOM % 10000))
kubectl -n security port-forward svc/lldap "$PORT:8080" >/dev/null 2>&1 &
PF=$!
trap 'kill "$PF" 2>/dev/null' EXIT
for _ in $(seq 1 20); do nc -z 127.0.0.1 "$PORT" 2>/dev/null && break; sleep 1; done
RC=0
exec > >(tee "$EV") 2>&1
{
  echo "chg-2026-11-28-112 lldap teamtest $(date -u +%FT%TZ)"
  for MODE in "$@"; do
    echo "-- $MODE"
    LLDAP_URL="http://127.0.0.1:$PORT" \
    LLDAP_ADMIN="$(kubectl -n security get secret lldap-secret -o jsonpath='{.data.LLDAP_USER_DN}' | base64 -d)" \
    LLDAP_ADMIN_PASS="$(kubectl -n security get secret lldap-secret -o jsonpath='{.data.LLDAP_LDAP_USER_PASS}' | base64 -d)" \
      "$PY" -I "$HERE/chg-2026-11-28-112-lldap-users.py" "$MODE" 2>&1 | grep -v -e '^  File' -e '^    ' -e '^Traceback'
    [ "${PIPESTATUS[0]}" -eq 0 ] || RC=1
  done
}
echo "EXIT $RC"
exit "$RC"
