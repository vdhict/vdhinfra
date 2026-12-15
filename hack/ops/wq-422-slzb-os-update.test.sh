#!/usr/bin/env bash
# Tests for hack/ops/wq-422-slzb-os-update.sh (Argus C1-C4, chg-2026-12-15-010). No cluster, no SLZB, no writes:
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

echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
