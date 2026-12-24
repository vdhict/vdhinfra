#!/bin/bash
# tsk-2026-12-20-508: remove the role comment on home_assistant. The comment holds the old role name and is the way
# back of the rename, so this refuses to run before the rename has been stable for 2 days.
# Output: ONE line with a verdict and numbers, never a role name. No set -x, psql stdout/stderr never echoed.
# Exit 0 cleared (or already empty), 3 too early or precondition not met (nothing changed), 2 query or connection failed.
set -u
NOT_BEFORE=1798113000 # 2026-12-24 12:50 Europe/Amsterdam (11:50 UTC); no override
export PGHOST=postgres16-rw.database.svc.cluster.local PGPORT=5432 PGCONNECT_TIMEOUT=10
q() { psql -X -q -A -t -v ON_ERROR_STOP=1 -d "$1" 2>/dev/null; }
fail() { echo "comment-clear: $*"; exit "${CODE:-2}"; }

now=$(date -u +%s) || fail "no clock"
case "$now" in ''|*[!0-9]*) fail "no clock";; esac
[ "$now" -ge "$NOT_BEFORE" ] || { CODE=3; fail "verdict=too-early seconds_left=$((NOT_BEFORE - now))"; }

comment() { q postgres <<<"SELECT count(*) FROM pg_roles WHERE rolname='home_assistant' AND shobj_description(oid,'pg_authid') IS NOT NULL;"; }
# The role must be the one in use: it exists and owns the recorder table.
owner=$(q home_assistant <<<"SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename='states' AND tableowner='home_assistant';") || fail "precheck query failed"
[ "$owner" = 1 ] || { CODE=3; fail "states_owned=$owner verdict=refused"; }
before=$(comment) || fail "query failed"
case "$before" in
0) echo "comment-clear: states_owned=1 comment_before=0 comment_after=0 verdict=already-empty"; exit 0 ;;
1) ;;
*) fail "unexpected precheck result" ;;
esac
q postgres >/dev/null <<<"COMMENT ON ROLE home_assistant IS NULL;" || fail "verdict=clear-failed"
after=$(comment) || fail "readback failed"
[ "$after" = 0 ] || fail "comment_before=1 comment_after=$after verdict=still-set"
echo "comment-clear: states_owned=1 comment_before=1 comment_after=0 verdict=cleared"
