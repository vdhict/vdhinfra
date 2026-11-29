#!/bin/sh
# chg-2026-11-28-104 C4: runs in the forgejo-drill INIT container after
# environment-to-ini. Reads an ALLOW-LIST of non-secret keys from
# /etc/drill/app.ini and exits 1 (pod never starts) if any value points at the
# live forge, MinIO, devtools or a non-cluster host, or a required switch is
# missing. Never reads or prints secret keys (SECRET_KEY, INTERNAL_TOKEN,
# JWT_SECRET, PASSWD, LFS_JWT_SECRET ...). Values that fail are printed as
# LIVE/BAD without the value, so no live hostname reaches the log.
set -u
INI=${1:-/etc/drill/app.ini}
get() { awk -v s="$1" -v k="$2" '
  /^\[/ {sec=substr($0,2,length($0)-2); next}
  sec==s { split($0,a,"="); key=a[1]; gsub(/[ \t]/,"",key);
           if (key==k) { v=substr($0,index($0,"=")+1); gsub(/^[ \t]+|[ \t]+$/,"",v); print v; exit } }' "$INI"; }
bad=0
chk() {  # section key expected-regex
  v=$(get "$1" "$2")
  if [ -z "$v" ]; then echo "MISSING [$1] $2"; bad=1; return; fi
  if printf %s "$v" | grep -qiE 'devtools|(^|[/.@])forge\.|forge-ssh|minio|svc\.cluster\.local\.|https://'; then
    echo "LIVE [$1] $2"; bad=1; return; fi
  if printf %s "$v" | grep -qiE "$3"; then echo "OK [$1] $2=$v"; else echo "BAD [$1] $2"; bad=1; fi
}
C='^(http://)?(127\.0\.0\.1|forgejo-drill\.forge-drill\.svc\.cluster\.local|forge-drill-pg-rw\.forge-drill\.svc\.cluster\.local)(:[0-9]+)?/?$'
chk server ROOT_URL "$C"
chk server LOCAL_ROOT_URL "$C"
chk server DOMAIN "$C"
chk server SSH_DOMAIN "$C"
chk server OFFLINE_MODE '^true$'
chk server DISABLE_SSH '^true$'
chk server START_SSH_SERVER '^false$'
chk database HOST "$C"
chk mailer ENABLED '^false$'
chk actions ENABLED '^false$'
chk mirror ENABLED '^false$'
chk cron ENABLED '^false$'
chk cron.update_mirrors ENABLED '^false$'
chk cron.sync_external_users ENABLED '^false$'
chk cron.update_checker ENABLED '^false$'
chk federation ENABLED '^false$'
chk oauth2 ENABLED '^false$'
chk openid ENABLE_OPENID_SIGNIN '^false$'
chk webhook ALLOWED_HOST_LIST '^loopback$'
chk metrics ENABLED '^false$'
chk session PROVIDER '^db$'
chk cache ADAPTER '^memory$'
chk queue TYPE '^level$'
# storage: any [storage*] section with a remote type is a stop
if awk '/^\[storage/ {s=1; next} /^\[/ {s=0} s && /^[ \t]*(STORAGE_TYPE|MINIO_ENDPOINT)[ \t]*=/ {f=1} END{exit !f}' "$INI"; then
  echo "LIVE [storage*] remote storage configured"; bad=1; else echo "OK [storage*] none (local)"; fi
if [ "$bad" -ne 0 ]; then echo "CONFIG-READBACK FAIL"; exit 1; fi
echo "CONFIG-READBACK PASS"
