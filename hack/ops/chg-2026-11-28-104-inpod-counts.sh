#!/bin/sh
# chg-2026-11-28-104 C2 (P3 + P7): runs INSIDE the DRILL pod only. Counts only.
# P3: users / admins from the drill DB via the CLI.
# P7: repos per owner on disk vs repos in the DB (API with the drill token),
#     compared in-pod as lower-case owner/name sets; only set sizes printed.
set -eu
echo "P3 users=$(forgejo admin user list 2>/dev/null | tail -n +2 | grep -c .) admins=$(forgejo admin user list --admin 2>/dev/null | tail -n +2 | grep -c .)"
T=$(cat /tmp/drill.tok); A=http://127.0.0.1:3000/api/v1
cd /data/git/gitea-repositories
for r in */*.git; do [ -d "$r" ] && printf '%s\n' "${r%.git}"; done | tr 'A-Z' 'a-z' | sort -u > /tmp/p7.disk
: > /tmp/p7.db; p=1
while :; do
  curl -fsS -H "Authorization: token $T" "$A/repos/search?limit=50&page=$p&private=true" > /tmp/p7.page
  c=$(grep -o '"clone_url":"[^"]*"' /tmp/p7.page | sed -E 's#.*/([^/]+/[^/]+)\.git"$#\1#' | tr 'A-Z' 'a-z' | tee -a /tmp/p7.db | grep -c . || true)
  [ "$c" -lt 50 ] && break; p=$((p+1)); [ $p -gt 20 ] && break
done
sort -u -o /tmp/p7.db /tmp/p7.db
both=$(grep -Fxf /tmp/p7.db /tmp/p7.disk | grep -c . || true)
donly=$(grep -Fxvf /tmp/p7.db /tmp/p7.disk | grep -c . || true)
bonly=$(grep -Fxvf /tmp/p7.disk /tmp/p7.db | grep -c . || true)
od=$(cut -d/ -f1 /tmp/p7.disk | sort -u | grep -c .); ob=$(cut -d/ -f1 /tmp/p7.db | sort -u | grep -c .)
echo "P7 disk=$(grep -c . /tmp/p7.disk) db=$(grep -c . /tmp/p7.db) both=$both disk_only=$donly db_only=$bonly owners_disk=$od owners_db=$ob"
: > /tmp/p7.disk; : > /tmp/p7.db; : > /tmp/p7.page
[ "$donly" -eq 0 ] && [ "$bonly" -eq 0 ]
