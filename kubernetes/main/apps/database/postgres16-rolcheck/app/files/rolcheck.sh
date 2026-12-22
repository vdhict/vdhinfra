#!/bin/bash
# tsk-2026-12-20-508 step 0: is a login role of postgres16 dirty (newline, or base64-looking name)?
# Output: ONE line with numbers only, never a role name. No set -x, no psql echo, psql stderr dropped.
# Exit 0 clean, 3 dirty, 2 query or connection failed, 1 anything else.
set -u
export PGHOST=postgres16-rw.database.svc.cluster.local PGPORT=5432 PGDATABASE=postgres PGCONNECT_TIMEOUT=10
# PGUSER and PGPASSWORD come from the pod env (CNPG superuser secret); never printed.

row=$(psql -X -q -A -t -F ' ' -v ON_ERROR_STOP=1 2>/dev/null <<'SQL'
SELECT
  (SELECT count(*) FROM pg_roles WHERE rolcanlogin),
  (SELECT count(*) FROM pg_roles WHERE rolname ~ '[\n\r]'),
  (SELECT count(*) FROM pg_roles WHERE rolname ~ '^[A-Za-z0-9+/]+=*\s*$' AND length(rolname) > 16),
  (SELECT count(*) FROM pg_roles WHERE rolcanlogin AND rolname !~ '^[a-z0-9_]+$'),
  (SELECT count(*) FROM pg_authid WHERE rolcanlogin AND rolpassword LIKE 'md5%'),
  (SELECT count(*) FROM pg_stat_activity WHERE datname = 'home_assistant' AND pid <> pg_backend_pid()),
  (SELECT coalesce(max(length(usename)), 0) FROM pg_stat_activity WHERE datname = 'home_assistant' AND pid <> pg_backend_pid()),
  (SELECT count(*) FROM pg_stat_activity WHERE datname = 'home_assistant' AND pid <> pg_backend_pid() AND usename ~ '[\n\r]'),
  (SELECT count(*) FROM pg_stat_activity WHERE datname = 'home_assistant' AND pid <> pg_backend_pid() AND usename ~ '^[A-Za-z0-9+/]+=*\s*$' AND length(usename) > 16),
  (SELECT count(DISTINCT usename) FROM pg_stat_activity WHERE datname = 'home_assistant' AND pid <> pg_backend_pid()),
  (SELECT setting FROM pg_settings WHERE name = 'password_encryption');
SQL
)
rc=$?
if [ "$rc" -ne 0 ]; then echo "rolcheck: query failed"; exit 2; fi

read -r login nl b64 nonstd md5 hs hlen hnl hb64 hdist pwenc <<<"$row"
for v in "$login" "$nl" "$b64" "$nonstd" "$md5" "$hs" "$hlen" "$hnl" "$hb64" "$hdist"; do
  case "$v" in ''|*[!0-9]*) echo "rolcheck: unexpected result"; exit 1;; esac
done
case "$pwenc" in ''|*[!a-z0-9-]*) pwenc='?';; esac

verdict=clean; code=0
if [ "$nl" -gt 0 ] || [ "$b64" -gt 0 ] || [ "$hnl" -gt 0 ] || [ "$hb64" -gt 0 ]; then verdict=dirty; code=3; fi
echo "rolcheck: login_roles=$login roles_with_newline=$nl roles_base64_like=$b64 login_roles_nonstandard=$nonstd md5_login_roles=$md5 ha_sessions=$hs ha_usernames=$hdist ha_usename_maxlen=$hlen ha_usename_newline=$hnl ha_usename_base64_like=$hb64 password_encryption=$pwenc verdict=$verdict"
exit "$code"
