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
s = http.server.HTTPServer(("127.0.0.1", 0), H)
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
      z2m_restart() { echo x >> "$WORK/z2m"; return 0; }
      kubectl() { echo "$*" >> "$WORK/kc"; }
      OLD_WD=aan; WD_SET=1; trap cleanup EXIT
      update_step ) >/dev/null 2>&1
    echo "$? $(wc -l < "$WORK/fake-req" | tr -d ' ') $(wc -l < "$WORK/esp" | tr -d ' ') $(wc -l < "$WORK/z2m" | tr -d ' ') $(grep -c 'runbook.z2m_watchdog\":\"aan' "$WORK/kc")"
  }
  check "S HTTP 500 -> exit 3, 1 POST, no wait, no Z2M restart, watchdog restored" '[ "$(u 500)" = "3 1 0 0 1" ]'
  check "S HTTP 404 -> exit 3, same"                                                '[ "$(u 404)" = "3 1 0 0 1" ]'
  check "S HTTP 200 -> continues (exit 0), waits on espRev, no Z2M restart here"    '[ "$(u 200)" = "0 1 1 0 1" ]'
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
check "A script exits 2 on bad args before any work"           '"$HERE/wq-422-slzb-os-update.sh" --go >/dev/null 2>&1; [ $? = 2 ]'

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
