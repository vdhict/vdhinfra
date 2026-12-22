#!/usr/bin/env bash
# Tests for hack/ops/wq-422-slzb-os-update.sh (Argus C1-C4, chg-2026-12-15-010; wq-423 OTA POST + args). No cluster, no SLZB, no writes:
# the script is sourced with WQ422_LIB=1 (functions only) and every device/cluster call is stubbed.
#   bash hack/ops/wq-422-slzb-os-update.test.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); printf 'ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$1"; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
WORK=$(mktemp -d "${TMPDIR:-/tmp}/wq422-test.XXXXXX")

load() { WQ422_LIB=1 source "$HERE/wq-422-slzb-os-update.sh"; log() { :; }; ops() { :; }; }

# ---------------------------------------------------------------- C1 firmware pin
( PASS=0; FAIL=0; load
  printf 'firmware-bytes' > "$WORK/fw.bin"
  SHA=$(shasum -a 256 "$WORK/fw.bin" | cut -d' ' -f1); SZ=$(wc -c < "$WORK/fw.bin" | tr -d ' ')
  install -d "$WORK/dl"
  check "C1 matching size + sha256 passes"     'fw_check "file://$WORK/fw.bin" "$SHA" "$SZ" "$WORK/dl"'
  check "C1 wrong sha256 stops"               '! fw_check "file://$WORK/fw.bin" "0000$SHA" "$SZ" "$WORK/dl"'
  check "C1 wrong size stops"                 '! fw_check "file://$WORK/fw.bin" "$SHA" "$((SZ + 1))" "$WORK/dl"'
  check "C1 download failure stops"           '! fw_check "file://$WORK/missing.bin" "$SHA" "$SZ" "$WORK/dl"'
  echo "$PASS $FAIL" > "$WORK/c1" )
read -r p f < "$WORK/c1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# ---------------------------------------------------------------- C2 baseline + lq fail-closed
( PASS=0; FAIL=0; load
  LOKI_PORT=1                                           # nothing listens: unreachable
  check "C2 lq prints nothing when Loki is unreachable" '[ -z "$(lq "sum(x)")" ]'
  curl() { printf '{"status":"error","error":"boom"}'; }
  check "C2 lq prints nothing on a Loki error answer"   '[ -z "$(lq "sum(x)")" ]'
  curl() { printf '{"status":"success","data":{"result":[]}}'; }
  check "C2 lq prints 0 on a successful empty result"   '[ "$(lq "sum(x)")" = 0 ]'
  B_LINES="";  B_DEV="";   check "C2 baseline unreadable stops"   '! baseline_ok'
  B_LINES=558; B_DEV="";   check "C2 baseline devices unreadable stops" '! baseline_ok'
  B_LINES=0;   B_DEV=0;    check "C2 baseline 0 stops"            '! baseline_ok'
  B_LINES=558; B_DEV=4;    check "C2 baseline devices below floor stops" '! baseline_ok'
  B_LINES=150; B_DEV=11;   check "C2 baseline lines below floor stops"   '! baseline_ok'
  B_LINES=558; B_DEV=11;   check "C2 normal baseline passes"      'baseline_ok'
  echo "$PASS $FAIL" > "$WORK/c2" )
read -r p f < "$WORK/c2"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# ---------------------------------------------------------------- C3 canary verdict
( PASS=0; FAIL=0; load
  B_LINES=558; B_DEV=11
  v() { C_LINES="$1"; C_DEV="$2"; C_INV="$3"; C_ZB="$4"; canary_verdict; }
  check "C3 healthy -> GREEN"                         '[ "$(v 540 11 0 20260311)" = GREEN ]'
  check "C3 devices baseline-1 -> GREEN"              '[ "$(v 540 10 0 20260311)" = GREEN ]'
  check "C3 devices baseline-2 -> RED"                '[ "$(v 540 9 0 20260311)" = RED ]'
  check "C3 lines < 80% -> RED"                       '[ "$(v 400 11 0 20260311)" = RED ]'
  check "C3 INVALID_PARAM seen -> RED"                '[ "$(v 540 11 3 20260311)" = RED ]'
  check "C3 radio fw changed -> RED"                  '[ "$(v 540 11 0 20261130)" = RED ]'
  check "C3 Loki gone (lines empty) -> UNREADABLE"    '[ "$(v "" 11 0 20260311)" = UNREADABLE ]'
  check "C3 Loki gone (all empty) -> UNREADABLE"      '[ "$(v "" "" "" 20260311)" = UNREADABLE ]'
  check "C3 SLZB unreachable (radio empty) -> UNREADABLE" '[ "$(v 540 11 0 "")" = UNREADABLE ]'
  check "C3 silent radio measured (0 lines) -> RED"   '[ "$(v 0 0 0 20260311)" = RED ]'
  echo "$PASS $FAIL" > "$WORK/c3" )
read -r p f < "$WORK/c3"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# ---------------------------------------------------------------- C4 rollback reads the version first
c4() {  # c4 <espRev the stub returns>: runs rollback in a subshell, prints "<exit> <flash calls> <z2m calls>"
  ( load
    : > "$WORK/flash"; : > "$WORK/z2m"
    slzb_param() { printf '%s' "$C4_VER"; }
    flash() { echo "$1" >> "$WORK/flash"; return 0; }
    z2m_restart() { echo x >> "$WORK/z2m"; return 0; }
    C4_VER="$1"; rollback "test" >/dev/null 2>&1 )
  echo "$? $(wc -l < "$WORK/flash" | tr -d ' ') $(wc -l < "$WORK/z2m" | tr -d ' ')"
}
check "C4 device on v3.4.7 -> one downgrade flash + Z2M restart"   '[ "$(c4 v3.4.7)" = "1 1 1" ]'
check "C4 update did not take (still v3.2.8) -> no flash, Z2M restart" '[ "$(c4 v3.2.8)" = "1 0 1" ]'
check "C4 SLZB unreachable -> no blind OTA, no Z2M restart, stop"   '[ "$(c4 "")" = "1 0 0" ]'
check "C4 unexpected version -> no blind OTA, stop"               '[ "$(c4 v9.9.9)" = "1 0 0" ]'

# ---------------------------------------------------------------- radio fw read after the flash: 3 tries
rf() {  # rf <reads...>: the stub answers each read in turn; prints "<verdict> <reads used>"
  ( load; RETRY_WAIT=0; : > "$WORK/rf"; printf '%s\n' "$@" > "$WORK/rf-answers"
    slzb_param() { echo x >> "$WORK/rf"; sed -n "$(wc -l < "$WORK/rf" | tr -d ' ')p" "$WORK/rf-answers"; }
    printf '%s %s' "$(radio_after_flash)" "$(wc -l < "$WORK/rf" | tr -d ' ')" )
}
check "R radio same on first read -> SAME, 1 read"            '[ "$(rf 20260311)" = "SAME 1" ]'
check "R one glitch then same -> SAME, 2 reads"               '[ "$(rf "" 20260311)" = "SAME 2" ]'
check "R two glitches then changed -> CHANGED, 3 reads"       '[ "$(rf "" "" 20261130)" = "CHANGED 3" ]'
check "R unreadable 3x -> UNREADABLE (no downgrade), 3 reads" '[ "$(rf "" "" "" 20260311)" = "UNREADABLE 3" ]'

# ---------------------------------------------------------------- OTA POST form (wq-423), fake SLZB
# A local HTTP server plays the SLZB: it records method, path, content type and body of each request and
# answers with the status code in $WORK/fake-code. Binds 127.0.0.1 on a free port; killed at the end.
fake_slzb() {
  python3 -I -c '
import http.server, json, sys
work = sys.argv[1]
class H(http.server.BaseHTTPRequestHandler):
    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        with open(work + "/fake-req", "a") as f:
            f.write(json.dumps({"method": self.command, "path": self.path,
                                "ctype": self.headers.get("Content-Type"), "body": body}) + "\n")
        code = int(open(work + "/fake-code").read().strip())
        reply = open(work + "/fake-reply").read().encode()
        self.send_response(code); self.send_header("Content-Length", str(len(reply))); self.end_headers()
        self.wfile.write(reply)
    do_GET = do_POST = _answer
    def log_message(self, *a): pass
import socketserver
class S(http.server.HTTPServer):
    def server_bind(self):   # HTTPServer.server_bind does a reverse DNS lookup (35 s measured on the Mini): skip it
        socketserver.TCPServer.server_bind(self); self.server_port = self.server_address[1]
s = S(("127.0.0.1", 0), H)
open(work + "/fake-port", "w").write(str(s.server_address[1]))
s.serve_forever()
' "$WORK" &
  FAKE_PID=$!
  for _ in $(seq 1 50); do [ -s "$WORK/fake-port" ] && return 0; sleep 0.1; done
  return 1
}
: > "$WORK/fake-req"; echo 200 > "$WORK/fake-code"; printf 'ok' > "$WORK/fake-reply"
if fake_slzb; then
  FAKE="http://127.0.0.1:$(cat "$WORK/fake-port")"
  req() { jq -r "$1" < "$WORK/fake-req" | tail -1; }
  # 200: one POST /api2, form-encoded, body exactly action=8&fwUrl=<encoded url>, nothing else
  ( load; SLZB="$FAKE"; ota_post "https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.4.7-ota.bin" ); RC=$?
  check "P 200 reply -> ota_post returns 0"                 '[ "$RC" = 0 ]'
  check "P one request sent"                                '[ "$(wc -l < "$WORK/fake-req" | tr -d " ")" = 1 ]'
  check "P method is POST (not GET)"                        '[ "$(req .method)" = POST ]'
  check "P path is /api2 without a query string"            '[ "$(req .path)" = /api2 ]'
  check "P content type is form-urlencoded"                 '[ "$(req .ctype)" = application/x-www-form-urlencoded ]'
  check "P body is action=8&fwUrl=<url> (pysmlight ESP form)" \
    '[ "$(req .body)" = "action=8&fwUrl=https%3A%2F%2Fupdates.smlight.tech%2Ffirmware%2Fslzb06x%2Fcore%2Fslzb-os-v3.4.7-ota.bin" ]'
  # the reply goes into the run log: HTTP code + first 200 chars, printable only
  printf 'x%.0s' $(seq 1 300) > "$WORK/fake-reply"
  LOGL=$( ( load; log() { printf '%s\n' "$*"; }; SLZB="$FAKE"; ota_post "https://x/y.bin" ) )
  check "P run log has HTTP code + body cut at 200 chars"   '[ "$LOGL" = "OTA reply: HTTP 200 body: '"'"'$(printf "x%.0s" $(seq 1 200))'"'"'" ]'
  printf 'ok' > "$WORK/fake-reply"

  # non-200 -> update_step stops with exit 3: no espRev wait, no reflash, no Z2M restart, watchdog trap restores
  u() {  # u <http code>: prints "<exit> <requests> <espRev reads> <z2m restarts> <watchdog restores>"
    echo "$1" > "$WORK/fake-code"; : > "$WORK/fake-req"; : > "$WORK/esp"; : > "$WORK/z2m"; : > "$WORK/kc"
    ( load; SLZB="$FAKE"; sleep() { :; }
      slzb_param() { echo x >> "$WORK/esp"; printf 'v3.4.7'; }
      slzb_uptime_min() { :; }
      z2m_restart() { echo x >> "$WORK/z2m"; return 0; }
      kubectl() { echo "$*" >> "$WORK/kc"; }
      OLD_WD=aan; WD_SET=1; trap cleanup EXIT
      update_step ) >/dev/null 2>&1
    echo "$? $(wc -l < "$WORK/fake-req" | tr -d ' ') $(wc -l < "$WORK/esp" | tr -d ' ') $(wc -l < "$WORK/z2m" | tr -d ' ') $(grep -c 'runbook.z2m_watchdog\":\"aan' "$WORK/kc")"
  }
  check "S HTTP 500 -> exit 3, 1 POST, no wait, no Z2M restart, watchdog restored" '[ "$(u 500)" = "3 1 0 0 1" ]'
  check "S HTTP 404 -> exit 3, same"                                                '[ "$(u 404)" = "3 1 0 0 1" ]'
  check "S HTTP 200 -> continues (exit 0), download check + wait read espRev, no Z2M restart here" '[ "$(u 200)" = "0 1 2 0 1" ]'
  # a real 500 still logs status refused + "nothing flashed" (C7 only changes 000)
  echo 500 > "$WORK/fake-code"
  R5=$( ( load; SLZB="$FAKE"; sleep() { :; }; ops() { printf '%s\n' "$2"; }; update_step ) 2>/dev/null )
  check "C7 HTTP 500 log line: refused, nothing flashed"  'printf "%s" "$R5" | jq -e "select(.status==\"refused\") | .rollback | test(\"nothing flashed\")" >/dev/null'
  kill "$FAKE_PID" 2>/dev/null; wait "$FAKE_PID" 2>/dev/null
else
  bad "P fake SLZB did not start"
fi
# no reply (HTTP 000, Argus C6/C7): poll espRev read-only for 10 min, then decide on what the SLZB runs
nr() {  # nr <espRev answer>: prints "<exit> <espRev reads> <ota_reply statuses>"; z2m restart never in update_step
  : > "$WORK/esp0"; : > "$WORK/ops0"
  ( load; SLZB="http://127.0.0.1:1"; sleep() { :; }; NR_ANS="$1"
    slzb_param() { echo x >> "$WORK/esp0"; printf '%s' "$NR_ANS"; }
    ops() { printf '%s\n' "$2" >> "$WORK/ops0"; }
    z2m_restart() { echo x >> "$WORK/z2m0"; }; update_step ) >/dev/null 2>&1
  echo "$? $(wc -l < "$WORK/esp0" | tr -d ' ') $(jq -r .status "$WORK/ops0" | paste -sd, -)"
}
: > "$WORK/z2m0"
check "C6 000 + device on v3.4.7 -> continue (exit 0) after 1 read"        '[ "$(nr v3.4.7)" = "0 1 unknown" ]'
check "C6 000 + still v3.2.8 after 10 min -> exit 3, 54 reads"             '[ "$(nr v3.2.8)" = "3 54 unknown,not_started" ]'
check "C6 000 + unreadable 10 min -> stop exit 1 hands-on, 54 reads"       '[ "$(nr "")" = "1 54 unknown,unknown" ]'
check "C6 000 never restarts Z2M inside update_step"                        '[ ! -s "$WORK/z2m0" ]'
check "C7 000 log line says unknown, never 'nothing flashed'"               '! grep -q "nothing flashed" "$WORK/ops0"'
# downgrade refused inside rollback -> RB says refused, Z2M still restarted, exit 1 (rollback path)
RBR=$( ( load; slzb_param() { printf 'v3.4.7'; }; flash() { OTA_CODE=500; return 3; }
         z2m_restart() { return 0; }; log() { printf '%s\n' "$*"; }; rollback test ) 2>&1; echo "rc=$?" )
check "S refused downgrade -> 'downgrade OTA refused (HTTP 500)', exit 1" \
  'printf "%s" "$RBR" | grep -q "downgrade OTA refused (HTTP 500)" && printf "%s" "$RBR" | grep -q "rc=1"'

# ---------------------------------------------------------------- 2026-12-21: device log, download start, restart phase
# All HTTP answers are stubbed (slzb_param, slzb_log_fetch, slzb_uptime_min, curl); sleep is a stub that plays
# the background log copier, so nothing waits in real time. Times are knobs: DL_START_S / DL_POLL_S count polls.

# --- log capture: new lines only, no duplicates, empty log is counted not fatal
( PASS=0; FAIL=0; load
  SLZB_LOG_DIR="$WORK/logs"; CHG=chg-test; SLZB_LOG_FILE=""; slzb_log_init
  LOGV=$'[a] one\n[b] two'; slzb_log_fetch() { printf '%s\n' "$LOGV"; }
  check "L first snap copies 2 lines"                 '[ "$(slzb_log_snap)" = 2 ]'
  check "L same buffer again copies nothing"          '[ "$(slzb_log_snap)" = 0 ]'
  LOGV=$'[b] two\n[c] three'
  check "L only the new line is appended"             '[ "$(slzb_log_snap)" = 1 ] && [ "$(wc -l < "$SLZB_LOG_FILE" | tr -d " ")" = 3 ]'
  check "L capture file is mode 600"                  '[ "$(stat -f %Lp "$SLZB_LOG_FILE" 2>/dev/null || stat -c %a "$SLZB_LOG_FILE")" = 600 ]'
  slzb_log_fetch() { :; }
  check "L empty device log: snap prints 0, no error" '[ "$(slzb_log_snap)" = 0 ]'
  slzb_log_init; slzb_log_fetch() { :; }; slzb_log_snap >/dev/null; slzb_log_snap >/dev/null
  check "L empty reads are counted"                   '[ "$LOG_EMPTY_READS" = 2 ]'
  LOGL=$( log() { printf '%s\n' "$*"; }; slzb_log_stop )
  check "L empty capture at the end is reported (warn)" 'printf "%s" "$LOGL" | grep -q "capture is EMPTY"'
  slzb_log_init; slzb_log_fetch() { printf '[x] hello\n'; }
  LOGL=$( log() { printf '%s\n' "$*"; }; slzb_log_stop )
  check "L stop makes a last copy and reports the size" 'printf "%s" "$LOGL" | grep -q "capture: 1 lines"'
  D2="$WORK/logs2"; mkdir -p "$D2"; chmod 755 "$D2"
  ( SLZB_LOG_DIR="$D2"; SLZB_LOG_FILE=""; slzb_log_init; echo "$SLZB_LOG_FILE" > "$WORK/lf1"; echo keep >> "$SLZB_LOG_FILE" )
  sleep 1.1
  ( SLZB_LOG_DIR="$D2"; SLZB_LOG_FILE=""; slzb_log_init; echo "$SLZB_LOG_FILE" > "$WORK/lf2" )
  check "L state dir is chmod 700 even when it existed"   '[ "$(stat -f %Lp "$D2" 2>/dev/null || stat -c %a "$D2")" = 700 ]'
  check "L file name has a timestamp"                     'grep -Eq "chg-test-[0-9]{8}T[0-9]{6}Z-slzb-device.log" "$WORK/lf1"'
  check "L a second attempt does not wipe the first log"  '[ "$(cat "$WORK/lf1")" != "$(cat "$WORK/lf2")" ] && grep -q keep "$(cat "$WORK/lf1")"'
  SLZB_LOG_FILE=""; slzb_log_init; slzb_log_fetch() { printf '[x] a\n'; }; slzb_log_stop >/dev/null 2>&1
  check "L .seen is removed at the end"                   '[ ! -e "$SLZB_LOG_FILE.seen" ]'
  echo "$PASS $FAIL" > "$WORK/l1" )
read -r p f < "$WORK/l1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# --- download start (flash/update_step with CHECK_DL): sleep plays the log copier
dl() {  # dl <scenario>: prints "<exit> <z2m restarts> <downgrade flashes> <esp reads> <signal>"
  : > "$WORK/z2m1"; : > "$WORK/esp1"; : > "$WORK/fl1"; : > "$WORK/ops1"
  ( load; DL_START_S=20; DL_POLL_S=5; SLZB_LOG_DIR="$WORK/logs1"; CHG=chg-dl; SLZB_LOG_FILE=""; slzb_log_init
    WAIT_TRIES=2; WAIT_FIRST_S=0; WAIT_STEP_S=0; NO_DL_WATCH_TRIES=3; NO_DL_WATCH_STEP_S=0
    SC="$1"; N=0
    ota_post() { OTA_CODE=200; return 0; }
    z2m_restart() { echo x >> "$WORK/z2m1"; }
    ops() { printf '%s\n' "$2" >> "$WORK/ops1"; }
    slzb_log_fetch() { case "$SC" in
        logline) [ "$N" -ge 2 ] && printf '[t] SocketServer | New client, id: 1\n[t] OTA | download started fw\n' ;;
        updline) printf '[t] Cloud | update check ok\n[t] SocketServer | New client, id: 1\n' ;;
        noise)   printf '[t] SocketServer | New client, id: 1\n[t] SocketServer | New client, id: %s\n' "$N" ;;
        *) : ;; esac; }
    sleep() { N=$((N + 1)); slzb_log_snap >/dev/null; }
    slzb_uptime_min() { case "$SC" in reboot) [ "$N" -ge 2 ] && echo 1 || echo 5000 ;; *) echo 5000 ;; esac; }
    slzb_param() { echo x >> "$WORK/esp1"
      case "$SC" in unreach) [ "$N" -ge 1 ] && return 0; printf 'v3.2.8' ;;
                    blip)    [ "$N" = 2 ] && return 0; printf 'v3.2.8' ;;
                    late)    [ "$N" -ge 6 ] && printf 'v3.4.7' || printf 'v3.2.8' ;;
                    newver)  printf 'v3.4.7' ;; *) printf 'v3.2.8' ;; esac; }
    update_step ) >/dev/null 2>&1
  echo "$? $(wc -l < "$WORK/z2m1" | tr -d ' ') $(grep -c . "$WORK/fl1") $(jq -r .status "$WORK/ops1" 2>/dev/null | paste -sd, -)"
}
dl_reads() { dl noise >/dev/null; wc -l < "$WORK/esp1" | tr -d ' '; }
dl_ops() { dl noise >/dev/null; cat "$WORK/ops1"; }
check "D download line in the new device log -> continues (exit 0)"      '[ "$(dl logline | cut -d" " -f1)" = 1 ]'   # wait_version then fails (device stays v3.2.8): exit 1 is rollback of the next step
check "D reboot seen (uptime reset) -> download started"                 '[ "$(dl reboot | cut -d" " -f1)" != 4 ] && ! dl reboot | grep -q no_download'
check "D no sign for the whole window (log noise only) -> exit 4, Z2M untouched" '[ "$(dl noise)" = "4 0 0 no_download" ]'
check "D no sign and empty device log -> exit 4, Z2M untouched"          '[ "$(dl none)" = "4 0 0 no_download" ]'
check "D device unreachable twice -> download started (not exit 4)"      '[ "$(dl unreach | cut -d" " -f1)" != 4 ]'
check "D already on the new version -> exit 0"                           '[ "$(dl newver | cut -d" " -f1)" = 0 ]'
check "D bare 'update' word in a non-OTA log line does not count -> exit 4" '[ "$(dl updline)" = "4 0 0 no_download" ]'
check "D unreachable once then reachable again -> download started"      '[ "$(dl blip | cut -d" " -f1)" != 4 ]'
check "D exit 4 only after the read-only watch (esp reads > poll reads)" '[ "$(dl_reads)" -gt 4 ]'
check "D exit 4 note: a flash may still run, power warning in the record" 'dl_ops | grep -q "do not power"'
check "D late start during the watch -> continues, no exit 4"            '[ "$(dl late | cut -d" " -f1)" != 4 ]'
check "D exit 4 never writes a rollback or restarts Z2M"                 '! dl noise | grep -q rolled_back'

# download_started alone: the window is counted in polls, not seconds
( PASS=0; FAIL=0; load; DL_START_S=20; DL_POLL_S=5; : > "$WORK/dsl"; sleep() { echo x >> "$WORK/dsl"; }
  slzb_param() { printf 'v3.2.8'; }; slzb_uptime_min() { echo 5000; }; SLZB_LOG_FILE=""
  download_started 5000 0; rc=$?
  check "D window 20s / 5s = 4 polls, rc 1 without a sign"  '[ "$rc" = 1 ] && [ "$(wc -l < "$WORK/dsl" | tr -d " ")" = 4 ]'
  echo "$PASS $FAIL" > "$WORK/d2" )
read -r p f < "$WORK/d2"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# --- slzb_uptime_min parser and restart_step
( PASS=0; FAIL=0; load
  curl() { printf 'HTTP/1.1 200 OK\r\nrespValuesArr: {"uptime":"[U_time]^ 37^17^45"}\r\n\r\n'; }
  check "U uptime 37d17h45m -> 54345 min"   '[ "$(slzb_uptime_min)" = 54345 ]'
  curl() { printf 'HTTP/1.1 200 OK\r\nrespValuesArr: {"uptime":"[U_time]^ 0^0^08"}\r\n\r\n'; }
  check "U uptime 0d0h08m (leading zero) -> 8 min" '[ "$(slzb_uptime_min)" = 8 ]'
  curl() { :; }
  check "U unreadable -> prints nothing"    '[ -z "$(slzb_uptime_min)" ]'
  echo "$PASS $FAIL" > "$WORK/u1" )
read -r p f < "$WORK/u1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

rs() {  # rs <scenario>: prints "<restart_step rc>"
  ( load; sleep() { :; }; REBOOT_TRIES=8; REBOOT_STEP_S=0; SC="$1"; K=0
    curl() { case "$SC" in refused) printf 'error';; *) printf 'ok';; esac; }
    slzb_param() { K=$((K + 1)); case "$SC" in gone) ;; *) printf 'v3.2.8';; esac; }
    : > "$WORK/upc"
    slzb_uptime_min() { echo x >> "$WORK/upc"; local c; c=$(wc -l < "$WORK/upc" | tr -d ' ')
      case "$SC" in good) [ "$c" -le 1 ] && echo 5000 || echo 1 ;;
                    higher) [ "$c" -le 1 ] && echo 5 || echo 9 ;;     # below 15 min but NOT lower than before
                    *) echo 54000 ;; esac; }
    restart_step >/dev/null 2>&1; echo $? )
}
check "R restart reply ok + uptime reset -> 0"                       '[ "$(rs good)" = 0 ]'
check "R restart refused (reply not ok) -> 3, nothing changed"       '[ "$(rs refused)" = 3 ]'
check "R accepted but uptime never resets -> 5"                      '[ "$(rs noreboot)" = 5 ]'
check "R uptime < 15 min but not lower than before -> 5 (no proof of reboot)" '[ "$(rs higher)" = 5 ]'
check "R never answers again -> 1 (state unknown)"                   '[ "$(rs gone)" = 1 ]'

# ---------------------------------------------------------------- C5 per-device baseline and canary (chg-2026-12-22-015 RED)
( PASS=0; FAIL=0; load
  D="0x0000000000000001 0x0000000000000002 0x0000000000000003 0x0000000000000004 0x0000000000000005 0x0000000000000006 0x0000000000000007 0x0000000000000008 0x0000000000000009 0x000000000000000a 0x000000000000000b 0x000000000000000c"
  OFF1=0x54ef441000d52d4b; OFF2=0xa4c13874a5e6db97
  raw() { printf '@ok\n'; printf '%s\n' "$@" | sort; }
  CANARY_MIN=45
  check "C5 window is 45 min"                           '[ "$CANARY_MIN" = 45 ]'
  # fake ha-cli: three devices fully unavailable, one of the working ones has one unavailable entity only
  fake="$WORK/ha-cli.sh"
  cat > "$fake" <<'EOS'
#!/usr/bin/env bash
echo "binary_sensor.0x54ef441000d52d4b_contact  unavailable  (Deursensor)"
echo "sensor.0x54ef441000d52d4b_battery  unavailable  (Deursensor Batterij)"
echo "sensor.0xa4c13874a5e6db97_soil  unavailable  (Boddemsensor boom)"
echo "sensor.0x0000000000000001_battery = 87  (Woonkamer Batterij)"
echo "sensor.0x0000000000000001_voltage  unavailable  (Woonkamer Spanning)"
echo "select.0xa4c138312930cf77_power_on_behavior  unavailable  (Stekker Power-on behavior)"
EOS
  chmod +x "$fake"; HA_CLI="$fake"
  check "C5 ha_scan reads"                              'ha_scan'
  check "C5 two fully unavailable devices found"        '[ "$(printf "%s\n" "$HA_UNAVAIL" | grep -c .)" = 2 ]'
  check "C5 partly unavailable device is not excluded"  '! printf "%s\n" "$HA_UNAVAIL" | grep -q 0000000000000001'
  check "C5 config-only entity does not mark a device unavailable" '! printf "%s\n" "$HA_UNAVAIL" | grep -q cf77'
  check "C5 name logged with the id"                    '[ "$(dev_name $OFF1)" = "$OFF1 (Deursensor)" ]'
  HA_CLI=/nonexistent; check "C5 ha_scan unreadable returns 1" '! ha_scan'
  HA_UNAVAIL="$OFF1
$OFF2"; HA_NAMES=""
  B_RAW=$(raw $D $OFF1); baseline_set
  check "C5 unavailable device left out of the base"    '[ "$B_DEV" = 12 ] && [ "$EXCL" = "$OFF1" ]'
  B_RAW=$(raw $D); baseline_set
  check "C5 base of 12 talkers"                         '[ "$B_DEV" = 12 ] && [ -z "$EXCL" ]'
  B_RAW=""; baseline_set; check "C5 unreadable Loki leaves B_DEV empty" '[ -z "$B_DEV" ]'
  B_RAW=$(raw $D); baseline_set
  cs() { C_RAW=$(raw "$@"); canary_set; }
  set -- $D; cs "$@"
  check "C5 all base devices back: none missing"        '[ "$C_DEV" = 12 ] && [ -z "$MISSING" ]'
  cs $(printf '%s ' $D | cut -d" " -f3-)
  check "C5 two silent devices are named"               '[ "$C_DEV" = 10 ] && [ "$(printf "%s\n" "$MISSING" | grep -c .)" = 2 ]'
  check "C5 allowed missing: 12 -> 2, 7 -> 1, 3 -> 1"   '[ "$(allowed_missing 12)" = 2 ] && [ "$(allowed_missing 7)" = 1 ] && [ "$(allowed_missing 3)" = 1 ]'
  B_LINES=558; C_LINES=540; C_INV=0; C_ZB=20260311
  check "C5 the 22-12 case (10 of 12) is GREEN"         '[ "$(canary_verdict)" = GREEN ]'
  cs $(printf '%s ' $D | cut -d" " -f4-)
  check "C5 three silent of 12 is RED"                  '[ "$(canary_verdict)" = RED ]'
  C_RAW=""; canary_set; check "C5 unreadable canary list is UNREADABLE" '[ "$(canary_verdict)" = UNREADABLE ]'
  echo "$PASS $FAIL" > "$WORK/c5" )
read -r p f < "$WORK/c5"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# ---------------------------------------------------------------- upload route (2026-12-22): local .bin to POST /esp32update
# The SLZB-OS v3.2.8 web UI (Settings, OTA, "Core OTA Update") submits #esp32otaForm: multipart/form-data, one file
# field named "update", POST /esp32update (read from the device's own /js/functions.js, 2026-12-22).
rm -f "$WORK/fake-port"; : > "$WORK/fake-req"; echo 200 > "$WORK/fake-code"; printf 'ok' > "$WORK/fake-reply"
install -d "$WORK/fw"
printf 'firmware-bytes-new' > "$WORK/fw/slzb-os-v3.4.7-ota.bin"; printf 'firmware-bytes-old' > "$WORK/fw/slzb-os-v3.2.8-ota.bin"
UP_SHA=$(shasum -a 256 "$WORK/fw/slzb-os-v3.4.7-ota.bin" | cut -d' ' -f1); UP_SZ=$(wc -c < "$WORK/fw/slzb-os-v3.4.7-ota.bin" | tr -d ' ')
OLD_SHA=$(shasum -a 256 "$WORK/fw/slzb-os-v3.2.8-ota.bin" | cut -d' ' -f1); OLD_SZ=$(wc -c < "$WORK/fw/slzb-os-v3.2.8-ota.bin" | tr -d ' ')
if fake_slzb; then
  FAKE="http://127.0.0.1:$(cat "$WORK/fake-port")"
  req() { jq -r "$1" < "$WORK/fake-req" | tail -1; }
  reqall() { jq -r "$1" < "$WORK/fake-req"; }
  nreq() { wc -l < "$WORK/fake-req" | tr -d ' '; }
  ( load; SLZB="$FAKE"; MODE=--go; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "$UP_SHA" "$UP_SZ" ); RC=$?
  check "U 200 reply -> ota_upload returns 0"                     '[ "$RC" = 0 ]'
  check "U one request sent"                                       '[ "$(nreq)" = 1 ]'
  check "U method is POST"                                         '[ "$(req .method)" = POST ]'
  check "U path is /esp32update without a query string"            '[ "$(req .path)" = /esp32update ]'
  check "U content type is multipart/form-data"                    '[[ "$(req .ctype)" == multipart/form-data\;* ]]'
  check "U form field is named update, file name kept"             'reqall .body | grep -q "name=\"update\"; filename=\"slzb-os-v3.4.7-ota.bin\""'
  check "U body carries the file bytes"                            'reqall .body | grep -q "firmware-bytes-new"'
  check "U body has no action=8 / fwUrl (that is the URL route)"   '! reqall .body | grep -Eq "action=8|fwUrl"'
  # hash check right before the upload: a wrong hash or size stops with exit 3 and sends NOTHING
  : > "$WORK/fake-req"
  ( load; SLZB="$FAKE"; MODE=--go; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "0000$UP_SHA" "$UP_SZ" ); RC=$?
  check "U wrong sha256 -> exit 3, nothing sent"                   '[ "$RC" = 3 ] && [ "$(nreq)" = 0 ]'
  ( load; SLZB="$FAKE"; MODE=--go; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "$UP_SHA" "$((UP_SZ + 1))" ); RC=$?
  check "U wrong size -> exit 3, nothing sent"                     '[ "$RC" = 3 ] && [ "$(nreq)" = 0 ]'
  ( load; SLZB="$FAKE"; MODE=--go; ota_upload "$WORK/missing.bin" "$UP_SHA" "$UP_SZ" ); RC=$?
  check "U missing file -> exit 3, nothing sent"                   '[ "$RC" = 3 ] && [ "$(nreq)" = 0 ]'
  ( load; SLZB="$FAKE"; MODE=--dry-run; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "$UP_SHA" "$UP_SZ" ); RC=$?
  check "U dry-run never uploads (exit 3, nothing sent)"           '[ "$RC" = 3 ] && [ "$(nreq)" = 0 ]'
  ( load; SLZB="$FAKE"; MODE=; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "$UP_SHA" "$UP_SZ" ); RC=$?
  check "U no mode never uploads"                                  '[ "$RC" = 3 ] && [ "$(nreq)" = 0 ]'
  echo 500 > "$WORK/fake-code"
  ( load; SLZB="$FAKE"; MODE=--go; ota_upload "$WORK/fw/slzb-os-v3.4.7-ota.bin" "$UP_SHA" "$UP_SZ" ); RC=$?
  check "U HTTP 500 -> ota_upload returns non-zero"                '[ "$RC" != 0 ]'
  # update_step in upload mode: the pinned new file goes to /esp32update, 500 -> exit 3 like the URL route
  uu() {  # uu <http code>: prints "<exit> <requests> <path> <z2m restarts> <watchdog restores>"
    echo "$1" > "$WORK/fake-code"; : > "$WORK/fake-req"; : > "$WORK/esp"; : > "$WORK/z2m"; : > "$WORK/kc"
    install -d "$WORK/fw"; printf 'firmware-bytes-new' > "$WORK/fw/slzb-os-v3.4.7-ota.bin"   # cleanup (EXIT trap) deletes FWDIR, as in a real run
    ( load; SLZB="$FAKE"; MODE=--go; OTA_MODE=upload; FWDIR="$WORK/fw"; SHA_NEW="$UP_SHA"; SIZE_NEW="$UP_SZ"; sleep() { :; }
      slzb_param() { echo x >> "$WORK/esp"; printf 'v3.4.7'; }
      slzb_uptime_min() { :; }
      z2m_restart() { echo x >> "$WORK/z2m"; return 0; }
      kubectl() { echo "$*" >> "$WORK/kc"; }
      OLD_WD=aan; WD_SET=1; trap cleanup EXIT
      update_step ) >/dev/null 2>&1
    echo "$? $(nreq) $(req .path) $(wc -l < "$WORK/z2m" | tr -d ' ') $(grep -c 'runbook.z2m_watchdog\":\"aan' "$WORK/kc")"
  }
  check "U update_step upload 500 -> exit 3, 1 POST to /esp32update, no Z2M restart, watchdog restored" '[ "$(uu 500)" = "3 1 /esp32update 0 1" ]'
  check "U update_step upload 200 -> continues (exit 0), 1 POST to /esp32update" '[ "$(uu 200)" = "0 1 /esp32update 0 1" ]'
  # URL route stays as it was: no /esp32update, a POST /api2
  : > "$WORK/fake-req"; echo 200 > "$WORK/fake-code"
  ( load; SLZB="$FAKE"; MODE=--go; OTA_MODE=url; sleep() { :; }; slzb_param() { printf 'v3.4.7'; }; slzb_uptime_min() { :; }; update_step ) >/dev/null 2>&1
  check "U URL route unchanged: POST /api2"                        '[ "$(req .path)" = /api2 ] && [ "$(req .method)" = POST ]'
  kill "$FAKE_PID" 2>/dev/null; wait "$FAKE_PID" 2>/dev/null
else
  bad "U fake SLZB did not start"
fi
# rollback in upload mode flashes the pinned OLD file by upload, in url mode by URL
rbm() {  # rbm <mode>: prints what flash() received
  ( load; OTA_MODE="$1"; FWDIR="$WORK/fw"; slzb_param() { printf 'v3.4.7'; }; z2m_restart() { return 0; }
    flash() { echo "$1" > "$WORK/flash-arg"; return 0; }; rollback t >/dev/null 2>&1 )
  cat "$WORK/flash-arg"
}
check "U rollback url mode -> flash(URL_OLD)"                      '[ "$(rbm url)" = "https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.2.8-ota.bin" ]'
# flash() picks the route: upload mode never calls ota_post
fr() {  # fr <mode>: prints "<ota_post calls> <ota_upload calls> <upload file basename>"
  : > "$WORK/fr"
  ( load; OTA_MODE="$1"; FWDIR="$WORK/fw"; sleep() { :; }; slzb_uptime_min() { :; }; slzb_param() { printf 'v3.4.7'; }
    ota_post() { echo post >> "$WORK/fr"; OTA_CODE=200; return 0; }
    ota_upload() { echo "up $(basename "$1")" >> "$WORK/fr"; OTA_CODE=200; return 0; }
    flash "https://updates.smlight.tech/firmware/slzb06x/core/slzb-os-v3.4.7-ota.bin" v3.4.7 ) >/dev/null 2>&1
  echo "$(grep -c '^post' "$WORK/fr") $(grep -c '^up' "$WORK/fr") $(grep '^up' "$WORK/fr" | cut -d' ' -f2)"
}
check "U flash url mode -> ota_post only"                          '[ "$(fr url)" = "1 0 " ]'
check "U flash upload mode -> ota_upload of the NEW file only"     '[ "$(fr upload)" = "0 1 slzb-os-v3.4.7-ota.bin" ]'
frb() {  # flash of the OLD url in upload mode picks the OLD file
  : > "$WORK/fr"
  ( load; OTA_MODE=upload; FWDIR="$WORK/fw"; sleep() { :; }; slzb_uptime_min() { :; }; slzb_param() { printf 'v3.2.8'; }
    ota_upload() { echo "up $(basename "$1")" >> "$WORK/fr"; OTA_CODE=200; return 0; }
    flash "$URL_OLD" v3.2.8 ) >/dev/null 2>&1
  cat "$WORK/fr"
}
check "U flash upload mode with the OLD url -> old file"           '[ "$(frb)" = "up slzb-os-v3.2.8-ota.bin" ]'
# argument parsing
pm() { ( load; parse_args "$@" >/dev/null; rc=$?; echo "$rc $OTA_MODE" ); }
check "U --ota-mode default is url"                                '[ "$(pm --dry-run)" = "0 url" ]'
check "U --ota-mode upload"                                        '[ "$(pm --dry-run --ota-mode upload)" = "0 upload" ]'
check "U --ota-mode url"                                           '[ "$(pm --dry-run --ota-mode url)" = "0 url" ]'
check "U --ota-mode bogus -> 2"                                    '[ "$(pm --dry-run --ota-mode ftp | cut -d" " -f1)" = 2 ]'
check "U --ota-mode without a value -> 2"                          '[ "$(pm --dry-run --ota-mode | cut -d" " -f1)" = 2 ]'
check "U --ota-mode upload with --go and --phase restart parses"   '[ "$(pm --go chg-2026-12-22-020 --phase restart --ota-mode upload | cut -d" " -f1)" = 0 ]'

# ---------------------------------------------------------------- argument parsing (wq-423)
pa() {  # pa <args...>: prints "<rc> <MODE> <CHG> <WINDOW> <OWNER_HOME>"
  ( load; parse_args "$@" >/dev/null; rc=$?; echo "$rc ${MODE:--} ${CHG:--} $WINDOW $OWNER_HOME" )
}
check "A --dry-run alone"                                      '[ "$(pa --dry-run)" = "0 --dry-run - day 0" ]'
check "A --dry-run --window day --confirm-owner-home (no chg)" '[ "$(pa --dry-run --window day --confirm-owner-home)" = "0 --dry-run - day 1" ]'
check "A --dry-run --window night"                             '[ "$(pa --dry-run --window night)" = "0 --dry-run - night 0" ]'
check "A --go chg --window day --confirm-owner-home"           '[ "$(pa --go chg-2026-12-18-001 --window day --confirm-owner-home)" = "0 --go chg-2026-12-18-001 day 1" ]'
check "A options before --go"                                  '[ "$(pa --confirm-owner-home --window day --go chg-2026-12-18-001)" = "0 --go chg-2026-12-18-001 day 1" ]'
check "A --go without chg id -> 2"                             '[ "$(pa --go | cut -d" " -f1)" = 2 ]'
check "A --go --window day (option as chg id) -> 2"            '[ "$(pa --go --window day | cut -d" " -f1)" = 2 ]'
check "A --go with a malformed chg id -> 2"                    '[ "$(pa --go wq-423 | cut -d" " -f1)" = 2 ]'
check "A --window bogus -> 2"                                  '[ "$(pa --dry-run --window evening | cut -d" " -f1)" = 2 ]'
check "A --window without a value -> 2"                        '[ "$(pa --dry-run --window | cut -d" " -f1)" = 2 ]'
check "A unknown option -> 2"                                  '[ "$(pa --dry-run --yes | cut -d" " -f1)" = 2 ]'
check "A no mode -> 2"                                         '[ "$(pa --window day | cut -d" " -f1)" = 2 ]'
check "A both modes -> 2"                                      '[ "$(pa --dry-run --go chg-2026-12-18-001 | cut -d" " -f1)" = 2 ]'
check "A --phase restart"                                      '[ "$(pa --dry-run --phase restart | cut -d" " -f1)" = 0 ]'
check "A --phase bogus -> 2"                                   '[ "$(pa --dry-run --phase reboot | cut -d" " -f1)" = 2 ]'
check "A --phase without a value -> 2"                         '[ "$(pa --dry-run --phase | cut -d" " -f1)" = 2 ]'
check "A script exits 2 on bad args before any work"           '"$HERE/wq-422-slzb-os-update.sh" --go >/dev/null 2>&1; [ $? = 2 ]'

# ---------------------------------------------------------------- canary active probe, lock, locale, OTA log (2026-12-22)
# The 22-12 RED: 13 of 19 base devices heard passively, 5 mains devices only publish when asked. The canary asks the
# silent ones (z2m_get, stubbed here: the real one publishes <id>/get through the Z2M pod) and counts the answers.
( PASS=0; FAIL=0; load; sleep() { :; }
  B_LINES=900; B_DEV=19; C_INV=0
  ALL=""; for i in $(seq 1 19); do ALL="$ALL$(printf '0x%016x' "$i")"$'\n'; done
  BASE_SET=$(printf '%s' "$ALL" | sed '/^$/d')
  PASSIVE=$(printf '%s' "$ALL" | head -13)                       # heard on their own
  SILENT5=$(printf '%s' "$ALL" | sed -n 14,18p)                  # mains devices, answer a get
  DEAD1=$(printf '%s' "$ALL" | sed -n 19p)                       # really dead: never answers
  CANARY_MIN=0; PROBE_WAIT_S=0; GOT=""; ASKED=""
  cs() { C_RAW=$(printf '@ok\n%s\n%s\n' "$PASSIVE" "$GOT" | sed '/^$/d'); canary_set; }
  dev_list() { printf '@ok\n%s\n%s\n' "$PASSIVE" "$GOT" | sed '/^$/d'; }
  dev_lines() { echo 885; }; invalid() { echo 0; }; slzb_param() { echo 20260311; }; loki_up() { return 0; }
  z2m_get() { ASKED="$ASKED $1"; case " $(echo $SILENT5) " in *" $1 "*) GOT="$GOT$1"$'\n' ;; esac; return 0; }
  VERDICT=""; canary >/dev/null 2>&1
  check "P 13 of 19 passive, 5 silent answer a get, 1 dead -> 18/19 GREEN"  '[ "$VERDICT" = GREEN ] && [ "$C_DEV" = 18 ]'
  check "P only the silent base devices were asked (6, not the 13 heard)"    '[ "$(echo $ASKED | wc -w | tr -d " ")" = 6 ]'
  # a real dead device must stay RED: 3 dead (more than allowed missing 3 -> need 4 dead)
  GOT=""; z2m_get() { ASKED="$ASKED $1"; return 0; }                           # nobody answers
  VERDICT=""; canary >/dev/null 2>&1
  check "P nobody answers the get (6 silent, 3 allowed) -> RED"             '[ "$VERDICT" = RED ] && [ "$C_DEV" = 13 ]'
  GOT=""; z2m_get() { case " $(echo $SILENT5 | cut -d" " -f1-2) " in *" $1 "*) GOT="$GOT$1"$'\n' ;; esac; return 0; }
  VERDICT=""; canary >/dev/null 2>&1
  check "P 2 of 6 silent answer, 4 stay dead -> RED"                         '[ "$VERDICT" = RED ] && [ "$C_DEV" = 15 ]'
  echo "$PASS $FAIL" > "$WORK/p1" )
read -r p f < "$WORK/p1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

( PASS=0; FAIL=0; load; sleep() { :; }
  B_LINES=900; B_DEV=19; BASE_SET=$(printf '0x%016x\n' $(seq 1 19))
  CANARY_MIN=0; PROBE_WAIT_S=0; ASKED=0
  dev_list() { printf '@ok\n%s\n' "$BASE_SET"; }; dev_lines() { echo 900; }; invalid() { echo 0; }
  slzb_param() { echo 20260311; }; loki_up() { return 0; }; z2m_get() { ASKED=1; }
  VERDICT=""; canary >/dev/null 2>&1
  check "P all heard passively -> GREEN and no get is sent"                  '[ "$VERDICT" = GREEN ] && [ "$ASKED" = 0 ]'
  dev_list() { :; }; VERDICT=""; canary >/dev/null 2>&1
  check "P Loki unreadable -> UNREADABLE, still no get"                      '[ "$VERDICT" = UNREADABLE ] && [ "$ASKED" = 0 ]'
  echo "$PASS $FAIL" > "$WORK/p2" )
read -r p f < "$WORK/p2"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# z2m_get: one kubectl exec into the Z2M pod, topic <id>/get with the state payload; failure is not fatal
( PASS=0; FAIL=0; load; KL="$WORK/kubectl.args"; : > "$KL"
  kubectl() { printf '%s\n' "$*" >> "$KL"; return 0; }
  z2m_get 0x00000000000000aa
  check "G z2m_get goes through kubectl exec in home-automation"             'grep -q "exec" "$KL" && grep -q "home-automation" "$KL"'
  check "G z2m_get names the device topic and its get"                       'grep -q "0x00000000000000aa" "$KL"'
  check "G z2m_get rejects a non 0x id (no injection)"                       '! z2m_get "0x1; rm -rf /" ; [ "$(grep -c "^-n home-automation exec" "$KL")" = 1 ]'
  kubectl() { return 1; }
  check "G a failed publish is not fatal"                                    'z2m_get 0x00000000000000bb'
  echo "$PASS $FAIL" > "$WORK/g1" )
read -r p f < "$WORK/g1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# lock gate: the slot ops/locks/ha.integ.zigbee2mqtt must name this change
( PASS=0; FAIL=0; load; L="$WORK/lock.x"
  LOCK_FILE="$L"
  check "L no lock file -> refused"                                          '! lock_ok chg-2026-12-22-021'
  echo "ha-engineer ts=2026-12-22T10:35:58Z reason=chg-2026-12-22-020" > "$L"
  check "L lock held by another change -> refused"                           '! lock_ok chg-2026-12-22-021'
  check "L lock held by this change -> ok"                                   'lock_ok chg-2026-12-22-020'
  check "L chg id is matched whole, not as prefix"                           '! lock_ok chg-2026-12-22-02'
  echo "$PASS $FAIL" > "$WORK/l1" )
read -r p f < "$WORK/l1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# locale: the base must be readable without a UTF-8 locale (comm and sort need one collation)
( PASS=0; FAIL=0
  check "X script sets LC_ALL=C itself (comm and sort stay consistent)"      '[ "$(env -u LC_ALL -u LANG LANG=C bash -c "WQ422_LIB=1; source $HERE/wq-422-slzb-os-update.sh; echo \$LC_ALL")" = C ]'
  echo "$PASS $FAIL" > "$WORK/x1" )
read -r p f < "$WORK/x1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

# "[CORE OTA] starting" is the device announcing the OTA task, not a download: no "download started"
( PASS=0; FAIL=0; load; DL_START_S=10; DL_POLL_S=5; sleep() { :; }
  slzb_param() { printf 'v3.2.8'; }; slzb_uptime_min() { echo 5000; }
  SLZB_LOG_FILE="$WORK/core.log"; printf '12:00:00 [CORE OTA] starting core OTA\n12:00:01 no event clients!\n' > "$SLZB_LOG_FILE"
  download_started 5000 0; rc=$?
  check "O '[CORE OTA] starting' alone is not a download sign"              '[ "$rc" = 1 ]'
  printf '12:00:05 [CORE OTA] downloading 1024 bytes\n' >> "$SLZB_LOG_FILE"
  download_started 5000 0; rc=$?
  check "O a real downloading line still counts"                            '[ "$rc" = 0 ]'
  echo "$PASS $FAIL" > "$WORK/o1" )
read -r p f < "$WORK/o1"; PASS=$((PASS + p)); FAIL=$((FAIL + f))

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
