#!/bin/bash
set -eu
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
export PATH="$PWD:$PATH" PQC_UDM_SCRIPT=fake-udm PQC_POLL=0
export sample=0123456789012345678901234567890123456789012=
cat > ssh <<'SH'
#!/bin/bash
echo "$@" >> argv
while [ "$1" = -o ]; do shift 2; done
[ "$1" = mini-host ] || exit 255
shift
exec /bin/bash -c "$*"
SH
cat > fake-udm <<'SH'
#!/bin/bash
[ "$#" = 2 ] && [ "$2" = "$peer" ] || exit 9
echo "$1" >> calls
case "$1" in
  status)
    [ "$scenario" != unavailable ] || exit 1
    len=0
    [ "$scenario" != existing ] || len=44
    printf '{"name":"%s","psk_len":%d,"interface_ip":"192.168.4.7/32"}\n' "$2" "$len" ;;
  set)
    [ "$(cat)" = "$sample" ] || exit 8
    touch changed
    [ "$scenario" != term ] || kill -TERM "$PPID"
    [ "$scenario" != failed ] ;;
  clear) [ "$scenario" != stuck ] ;;
  *) exit 9 ;;
esac
SH
cat > openssl <<'SH'
#!/bin/bash
[ "$*" = "rand -base64 32" ] && echo "$sample"
SH
cat > pbcopy <<'SH'
#!/bin/bash
case "$(cat)" in
  "") echo wipe >> calls ;;
  "PresharedKey = $sample") echo copy >> calls ;;
  *) echo invalid >> calls; exit 1 ;;
esac
SH
cat > route <<'SH'
#!/bin/bash
[ "$*" = "-n get 192.168.4.1" ] || exit 1
dev=en0
if [ "$scenario" = active ] || [ -f observed ]; then
  dev=utun12
elif [ -f changed ]; then
  touch observed
fi
echo "  interface: $dev"
SH
cat > ping <<'SH'
#!/bin/bash
case "$*" in
  *192.168.4.1) touch pinged; [ "$scenario" != timeout ] ;;
  *192.168.4.7)
    [ "$scenario" != unreachable ] || exit 2
    [ -f changed ] || exit 0
    if [ ! -f observed ]; then
      touch observed
      [ "$scenario" != disconnected ] || exit 255
      [ "$scenario" = continuous ] || exit 2
    fi
    touch pinged ;;
  *) exit 9 ;;
esac
SH
chmod +x ssh fake-udm openssl pbcopy route ping

check() {
  export scenario=$1 peer=$3 PQC_WAIT=${6:-4}
  mkdir "$scenario"
  cd "$scenario"
  : > calls
  : > argv
  rc=0
  /bin/bash "$here/pqc-wg-psk-manual.sh" "$2" "$peer" </dev/null >out 2>err || rc=$?
  actual=$(paste -sd ' ' calls)
  if [ "$rc" != "$4" ] || [ "$actual" != "$5" ] || grep -Fq "$sample" out err argv; then
    echo "FAIL $scenario (exit $rc, calls $actual)"
    exit 1
  fi
  if [ "$rc" = 0 ] && [ "$2" != rollback ]; then
    test -f pinged
    test -f observed
  fi
  if [ "$rc" = 3 ]; then
    grep -Fq "pqc-wg-psk-manual.sh rollback '$peer'" err
  fi
  echo "ok $scenario"
  cd ..
}
mac='MacBook Sander'
check laptop mac "$mac" 0 'status set copy wipe'
check router router VDHMOBRTR 0 'status set copy wipe'
check existing mac "$mac" 1 status
check unavailable mac "$mac" 1 status
check active mac "$mac" 1 status
check unreachable router VDHMOBROUTER 1 status
check wrong mac VDHMOBRTR 64 ''
check unknown rollback other 64 ''
check failed mac "$mac" 1 'status set clear wipe'
check term mac "$mac" 1 'status set clear wipe'
check timeout mac "$mac" 1 'status set copy clear wipe' 2
check continuous router VDHMOBROUTER 1 'status set copy clear wipe' 2
check disconnected router VDHMOBRTR 1 'status set copy clear wipe' 2
check direct rollback VDHMOBRTR 0 'clear wipe'
check stuck rollback "$mac" 3 'clear clear clear wipe'

# Exercise the real read-only helper without contacting UniFi or reading credentials.
export HOME="$PWD"
mkdir -p Code/homelab-migration/config
echo dummy > Code/homelab-migration/config/unifi-api-key
cat > curl <<'SH'
#!/bin/bash
case "$*" in
  *PUT*) exit 9 ;;
  */users) cat users ;;
  *) exit 9 ;;
esac
SH
chmod +x curl
record='{"name":"MacBook Sander","preshared_key":"hidden","interface_ip":"192.168.4.3"}'
echo "[$record]" > users
/bin/bash "$here/pqc-udm-wg-psk.sh" status "$mac" >out 2>err
test ! -s err
echo '{"name":"MacBook Sander","psk_len":6,"interface_ip":"192.168.4.3"}' | cmp - out
echo "[$record,$record]" > users
if /bin/bash "$here/pqc-udm-wg-psk.sh" status "$mac" >out 2>err; then exit 1; fi
test ! -s out && test ! -s err
echo "ok status"
