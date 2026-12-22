#!/bin/bash
# tsk-2026-12-20-508: give the dirty HA login role of postgres16 the name home_assistant.
# MODE=check   read-only: are the preconditions met? (no change)
# MODE=rename  rename the dirty owner of home_assistant.public.states, keep the old name as role comment
# MODE=revert  rename home_assistant back to the name kept in that comment
# Output: ONE line with a verdict and numbers, never a role name. No set -x, psql stdout/stderr never echoed.
# Exit 0 ok, 3 precondition not met (nothing changed), 2 query or connection failed.
set -u
export PGHOST=postgres16-rw.database.svc.cluster.local PGPORT=5432 PGCONNECT_TIMEOUT=10
q() { psql -X -q -A -t -v ON_ERROR_STOP=1 -d "$1" 2>/dev/null; }
fail() { echo "rename: mode=$MODE $*"; exit "${CODE:-2}"; }

DIRTY="(rolname ~ '[\n\r]' OR (rolname ~ '^[A-Za-z0-9+/]+=*\s*$' AND length(rolname) > 16))"
pre=$(q home_assistant <<SQL
SELECT
  (SELECT count(*) FROM pg_roles WHERE $DIRTY AND rolname = (SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='states')),
  (SELECT count(*) FROM pg_roles WHERE rolname = 'home_assistant'),
  (SELECT count(*) FROM pg_roles WHERE $DIRTY),
  (SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner = (SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='states')),
  (SELECT count(*) FROM pg_tables WHERE schemaname='public'),
  (SELECT count(*) FROM pg_authid WHERE rolname = (SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='states') AND rolpassword LIKE 'md5%');
SQL
) || fail "precheck query failed"
IFS='|' read -r owner_dirty target dirty owned total md5 <<<"$pre"
for v in "$owner_dirty" "$target" "$dirty" "$owned" "$total" "$md5"; do
  case "$v" in ''|*[!0-9]*) fail "unexpected precheck result";; esac
done
summary="owner_dirty=$owner_dirty target_exists=$target dirty_roles=$dirty tables_owned=$owned tables=$total md5=$md5"

case "$MODE" in
check)
  [ "$owner_dirty" = 1 ] && [ "$target" = 0 ] || { CODE=3; fail "$summary verdict=not-ready"; }
  echo "rename: mode=check $summary verdict=ready" ;;
rename)
  [ "$owner_dirty" = 1 ] && [ "$target" = 0 ] || { CODE=3; fail "$summary verdict=refused"; }
  q home_assistant >/dev/null <<SQL || fail "$summary verdict=rename-failed"
BEGIN;
SELECT tableowner AS old FROM pg_tables WHERE schemaname='public' AND tablename='states' \gset
ALTER ROLE :"old" RENAME TO home_assistant;
COMMENT ON ROLE home_assistant IS :'old';
COMMIT;
SQL
  after=$(q home_assistant <<<"SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner='home_assistant';") || fail "readback failed"
  [ "$after" = "$owned" ] || fail "$summary tables_after=$after verdict=ownership-mismatch"
  echo "rename: mode=rename $summary tables_after=$after verdict=renamed" ;;
revert)
  kept=$(q postgres <<<"SELECT count(*) FROM pg_roles WHERE rolname='home_assistant' AND shobj_description(oid,'pg_authid') IS NOT NULL;") || fail "query failed"
  [ "$kept" = 1 ] || { CODE=3; fail "$summary kept_name=$kept verdict=refused"; }
  q postgres >/dev/null <<'SQL' || fail "$summary verdict=revert-failed"
BEGIN;
SELECT shobj_description(oid,'pg_authid') AS old FROM pg_roles WHERE rolname='home_assistant' \gset
ALTER ROLE home_assistant RENAME TO :"old";
COMMENT ON ROLE :"old" IS NULL;
COMMIT;
SQL
  echo "rename: mode=revert $summary verdict=reverted" ;;
*) fail "unknown mode" ;;
esac
