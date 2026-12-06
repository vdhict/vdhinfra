#!/usr/bin/env bash
# Test for hack/ops/chg-2026-10-20-001-dotnet-desk-0cc9bc7-build-sign.sh (Argus qa_failed 2026-10-19T22:53:08Z):
#   F1  with a dead port-forward PID the EXIT trap still resets the auth file, removes KWORK, runs the C2 trap scan and
#       writes the EXIT line; the exit code carries the trap's verdict (1 = original, 99 = real header found).
#   F2  the C2 rule v2 classifier (stdin cases) and its use in the trap scan (synthetic -> PASS, real-shaped -> FAIL).
#   control: the pre-fix cleanup line ([ -n "$PF" ] && kill) under errexit writes no EXIT line, so the test detects F1.
# Loads the script's own '# >>> c2-trap' .. '# <<< c2-trap' block; never fetches a key, never touches the registry.
# Fixtures live under /private/tmp/pp-c2trap-test.* (outside $HOME/Code, the session scratch and $TMPDIR) and are
# emptied with ': >' at the end. Headers are assembled at run time, so this file is no C2 hit itself.
#
#   hack/ops/test-chg-2026-10-20-001-trap.sh [script]
set -uo pipefail
SCRIPT=${1:-"$(cd "$(dirname "$0")" && pwd)/chg-2026-10-20-001-dotnet-desk-0cc9bc7-build-sign.sh"}
BLOCK=$(sed -n '/^# >>> c2-trap/,/^# <<< c2-trap/p' "$SCRIPT")
[ -n "$BLOCK" ] || { echo "no c2-trap block in $SCRIPT" >&2; exit 2; }
echo "script $SCRIPT sha256 $(shasum -a 256 "$SCRIPT" | cut -d' ' -f1)"
ROOT=$(mktemp -d /private/tmp/pp-c2trap-test.XXXXXX)
HB="-----BEGIN ENCRYPTED SIG""STORE PRIVATE KEY-----"; HE="-----END ENCRYPTED SIG""STORE PRIVATE KEY-----"
P=0; F=0
ok() { if [ "$2" = 0 ]; then P=$((P + 1)); echo "ok   $1"; else F=$((F + 1)); echo "FAIL $1"; fi; }

# --- F2 classifier, stdin only
eval "$(printf '%s\n' "$BLOCK" | sed -n '/^read -r -d .. C2CLS/,/^PERL$/p')"
cls() { printf '%b' "$1" | perl -e "$C2CLS"; }
B64=TESTONLYNOTAKEYTESTONLYNOTAKEYTESTONLYNOTAKEYTESTONLYNOTAKEY0000
[ "$(cls "$HB\nFAKEKEYBODY\n$HE\n")" = "0 1" ]; ok "classifier: pure fake block -> 0 1" $?
[ "$(cls "$HB\nFAKEKEYBODY\n$B64\n$HE\n")" = "1 0" ]; ok "classifier: fake plus base64 line -> 1 0" $?
[ "$(cls "$HB\nXFAKEKEYBODY\n$HE\n")" = "1 0" ]; ok "classifier: FAKEKEYBODY with prefix -> 1 0" $?
[ "$(cls "$HB\nFAKEKEYBODY\n")" = "1 0" ]; ok "classifier: missing END -> 1 0" $?
[ "$(cls "$HB\nFAKEKEYBODY\n$HE\n$HB\n$B64\n$HE\n")" = "1 1" ]; ok "classifier: fake and real block -> 1 1" $?
[ "$(cls "{\"value\":\"$HB\\\\\\\\nFAKEKEYBODY\\\\\\\\n$HE\\\\\\\\n\"}")" = "0 1" ]; ok "classifier: JSON-escaped fake -> 0 1" $?

# --- F1 trap with a dead port-forward PID
true & DEAD=$!; wait "$DEAD"
kill -0 "$DEAD" 2>/dev/null && { echo "pid $DEAD unexpectedly alive" >&2; exit 2; }
run_case() {  # $1 name, $2 synthetic|real, $3 block text
  local c="$ROOT/$1"
  mkdir -p "$c/home/Code" "$c/scratch" "$c/tmp" "$c/work" "$c/kwork" "$c/auth"
  if [ "$2" = synthetic ]; then printf '%s\nFAKEKEYBODY\n%s\n' "$HB" "$HE" > "$c/home/Code/fixture.txt"
  else printf '%s\n%s\n%s\n' "$HB" "$B64" "$HE" > "$c/home/Code/fixture.txt"; fi
  printf '{"auths":{"forge.example":{"auth":"TESTONLY"}}}\n' > "$c/auth/auth.json"
  OUT=$( (
    set -euo pipefail
    HOME="$c/home"; SCRATCH="$c/scratch"; TMPD="$c/tmp"; WORK="$c/work"; KWORK="$c/kwork"; KEYFILE="$KWORK/cosign.key"
    AUTHDIR="$c/auth"; AUTH="$AUTHDIR/auth.json"; PF=$DEAD; KEY_FETCHED=1; SCAN_DONE=0
    eval "$3"
    trap cleanup EXIT
    exit 1
  ) 2>&1 ); CODE=$?
  printf '%s\n' "$OUT" | sed "s/^/   [$1] /"
  : > "$c/home/Code/fixture.txt"
}
has() { printf '%s\n' "$OUT" | grep -qF -- "$1"; }

run_case synthetic synthetic "$BLOCK"
[ "$CODE" = 1 ]; ok "F1 synthetic: exit code is the original 1" $?
has "auth file reset: {\"auths\":{}}"; ok "F1 synthetic: auth file reset" $?
[ "$(cat "$ROOT/synthetic/auth/auth.json")" = '{"auths":{}}' ]; ok "F1 synthetic: auth.json is empty auths" $?
[ ! -e "$ROOT/synthetic/kwork" ]; ok "F1 synthetic: KWORK removed" $?
has "C2 key-header scan (trap)"; ok "F1 synthetic: trap scan ran" $?
has "real=0 synthetic=1, PASS"; ok "F1 synthetic: trap scan real=0 synthetic=1 PASS" $?
has "EXIT 1 "; ok "F1 synthetic: EXIT line written" $?

run_case real real "$BLOCK"
[ "$CODE" = 99 ]; ok "F1 real-shaped: exit code 99" $?
has "real=1 synthetic=0, FAIL"; ok "F1 real-shaped: trap scan real=1 FAIL" $?
has "EXIT 99 "; ok "F1 real-shaped: EXIT 99 line written" $?
[ ! -e "$ROOT/real/kwork" ]; ok "F1 real-shaped: KWORK removed" $?

OLD=$(printf '%s\n' "$BLOCK" | sed -e '/^  set +e$/d' -e 's/^  \[ -z "\$PF" \] || kill "\$PF" 2>\/dev\/null || true$/  [ -n "$PF" ] \&\& kill "$PF" 2>\/dev\/null/')
[ "$OLD" != "$BLOCK" ]; ok "control: pre-fix cleanup line substituted" $?
run_case control synthetic "$OLD"
! has "EXIT "; ok "control: pre-fix trap writes no EXIT line (F1 reproduced)" $?

echo "RESULT pass=$P fail=$F (fixtures emptied under $ROOT)"
[ "$F" = 0 ]
