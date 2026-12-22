#!/bin/bash
# tsk-2026-12-20-508 trap A. Proves ALTER ROLE ... RENAME on a role named base64-like plus newline.
# Never prints a role name or password. No set -x. Exit: 0 all hold, N assertion N failed, 2 connection or query failure.
set -u
export PGHOST=pgtest-rw.ha-twin.svc.cluster.local PGPORT=5432 PGDATABASE=pgtest PGCONNECT_TIMEOUT=10
DIRTY=$'cGd0ZXN0X3Byb2JlX3VzZXI=\n'   # base64 of a synthetic name, plus newline
DIRTY2=$'cGd0ZXN0X21kNV91c2Vy\n'      # second dirty role, md5 password
CLEAN=pgtest_probe_user
CLEAN2=pgtest_md5_user
PW1=$(head -c 24 /dev/urandom | base64 | tr -d '=+/\n')
PW2=$(head -c 24 /dev/urandom | base64 | tr -d '=+/\n')
PW3=$(head -c 24 /dev/urandom | base64 | tr -d '=+/\n')

su() { PGUSER="$SUUSER" PGPASSWORD="$SUPASS" psql -X -q -A -t -v ON_ERROR_STOP=1 "$@" 2>/dev/null; }
as() { local u="$1" p="$2"; shift 2; PGUSER="$u" PGPASSWORD="$p" psql -X -q -A -t -v ON_ERROR_STOP=1 "$@" 2>/dev/null; }
fail() { echo "probe: assertion $1 failed"; exit "$1"; }
die()  { echo "probe: connection or query failure at step $1"; exit 2; }
want() { # want <n> <expected> <actual>
  [ "$3" = "$2" ] || fail "$1"
  echo "probe: assertion $1 ok"
}

# Wait for pgtest (the Job starts together with the Cluster): up to about 240 s.
i=0
until su -c "SELECT 1" >/dev/null; do
  i=$((i+1)); [ "$i" -ge 48 ] && die 0
  sleep 5
done

# Setup (superuser): two dirty roles, scram and md5; the scram role owns a table in its own database.
su -c "SET password_encryption='scram-sha-256'; SELECT format('CREATE ROLE %I LOGIN PASSWORD %L;', E'$DIRTY', '$PW1')" -o /tmp/s1.sql >/dev/null || die 1
su -f /tmp/s1.sql >/dev/null || die 1
su -c "SET password_encryption='md5'; SELECT format('CREATE ROLE %I LOGIN PASSWORD %L;', E'$DIRTY2', '$PW2')" -o /tmp/s2.sql >/dev/null || die 1
su -c "SET password_encryption='md5'" -f /tmp/s2.sql >/dev/null || die 1
rm -f /tmp/s1.sql /tmp/s2.sql
su -c "SELECT format('GRANT ALL ON SCHEMA public TO %I;', E'$DIRTY')" -o /tmp/g.sql >/dev/null; su -f /tmp/g.sql >/dev/null || die 1; rm -f /tmp/g.sql
su -c "SELECT format('GRANT CREATE ON DATABASE pgtest TO %I;', E'$DIRTY')" -o /tmp/g.sql >/dev/null; su -f /tmp/g.sql >/dev/null || die 1; rm -f /tmp/g.sql

# 1-3: the dirty role really logs in with the dirty shape (the production symptom).
r=$(as "$DIRTY" "$PW1" -c "SELECT length(current_user) > 16 AND current_user ~ E'\n' AND current_user ~ '^[A-Za-z0-9+/=\s]+\$'") || die 2
want 1 t "$r"
as "$DIRTY" "$PW1" -c "CREATE TABLE probe_t (id int); INSERT INTO probe_t VALUES (1),(2)" >/dev/null || die 3
before=$(su -c "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner ~ E'\n'") || die 3
want 2 1 "$before"
md5pre=$(su -c "SELECT count(*) FROM pg_authid WHERE rolname ~ E'\n' AND rolpassword LIKE 'md5%'") || die 3
want 3 1 "$md5pre"

# Rename (superuser, no recorder session of the old role is open: probe sessions above are closed).
su -c "SELECT count(*) FROM pg_stat_activity WHERE usename ~ E'\n'" | grep -qx 0 || fail 4
su -c "SELECT format('ALTER ROLE %I RENAME TO %I;', E'$DIRTY', '$CLEAN')" -o /tmp/r.sql >/dev/null; su -f /tmp/r.sql >/dev/null || die 4
su -c "SELECT format('ALTER ROLE %I RENAME TO %I;', E'$DIRTY2', '$CLEAN2')" -o /tmp/r.sql >/dev/null; su -f /tmp/r.sql >/dev/null || die 4
rm -f /tmp/r.sql
echo "probe: assertion 4 ok"

# 5: md5 password is wiped by the rename (role name is the salt); scram password survives the rename.
r=$(su -c "SELECT (SELECT rolpassword IS NULL FROM pg_authid WHERE rolname='$CLEAN2') AND (SELECT rolpassword LIKE 'SCRAM-SHA-256%' FROM pg_authid WHERE rolname='$CLEAN')") || die 5
want 5 t "$r"

# 6-8: set password again, new clean session: name clean, same table ownership, select and insert still work.
su -c "ALTER ROLE $CLEAN PASSWORD '$PW3'" >/dev/null || die 6
r=$(as "$CLEAN" "$PW3" -c "SELECT length(current_user) = 17 AND current_user !~ E'\n' AND current_user = 'pgtest_probe_user'") || die 6
want 6 t "$r"
after=$(su -c "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename='probe_t' AND tableowner='$CLEAN'") || die 7
want 7 1 "$after"
r=$(as "$CLEAN" "$PW3" -c "INSERT INTO probe_t VALUES (3); SELECT count(*) FROM probe_t" | tail -1) || die 8
want 8 3 "$r"

# 9-10: init-db trap, emulated: postgres-init creates the role named by INIT_POSTGRES_USER when it is missing.
# With the dirty name against the renamed situation it makes the dirty role again; with the clean name it adds none.
su -c "SELECT format('CREATE ROLE %I LOGIN;', E'$DIRTY') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = E'$DIRTY')" -o /tmp/i.sql >/dev/null; su -f /tmp/i.sql >/dev/null || die 9; rm -f /tmp/i.sql
r=$(su -c "SELECT count(*) FROM pg_roles WHERE rolname ~ E'\n'") || die 9
want 9 1 "$r"   # dirty role reborn when the dirty name is still fed to init: why the field must be fixed first
su -c "SELECT format('DROP ROLE %I;', E'$DIRTY')" -o /tmp/d.sql >/dev/null; su -f /tmp/d.sql >/dev/null || die 10; rm -f /tmp/d.sql
su -c "SELECT format('CREATE ROLE %I LOGIN;', '$CLEAN') WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$CLEAN')" -o /tmp/i.sql >/dev/null; su -f /tmp/i.sql >/dev/null || die 10; rm -f /tmp/i.sql
r=$(su -c "SELECT count(*) FROM pg_roles WHERE rolname ~ E'\n'") || die 10
want 10 0 "$r"

echo "probe: password_encryption_default=$(su -c "SHOW password_encryption") all assertions hold"
exit 0
