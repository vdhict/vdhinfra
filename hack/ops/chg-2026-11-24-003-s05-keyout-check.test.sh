#!/usr/bin/env bash
# Tests for chg-2026-11-24-003-s05-keyout-check.sh (classify mode, offline; no cluster).
#   chg-2026-11-24-003-s05-keyout-check.test.sh [REAL_KEYOUT_DRY_OUTPUT]
# The optional argument is a real `key-out.sh dry` capture taken with the key out (rc 1); it must PASS (key out).
# Fixtures go to a mktemp dir; nothing is deleted (AGR-121).
set -uo pipefail
C="$(cd "$(dirname "$0")" && pwd)/chg-2026-11-24-003-s05-keyout-check.sh"
D=$(mktemp -d "${TMPDIR:-/tmp}/s05-test.XXXXXX")
ES='Error from server (NotFound): externalsecrets.external-secrets.io "atlas-devtenant-build-key" not found'
SEC='Error from server (NotFound): secrets "atlas-devtenant-build-key" not found'
pass=0; failn=0
t() { # name expected(PASS|FAIL|KEYIN) rc file
  local out vrc got=OTHER; out=$(bash "$C" classify "$4" "$3"); vrc=$?
  # each verdict needs both its line and its exit code: PASS (key out) rc 0, FAIL rc 1, KEY-IN rc 3 (Argus C2: not green)
  case "$out" in
    "S0.5 key-out: PASS (key out)") [ "$vrc" -eq 0 ] && got=PASS ;;
    "S0.5 key-out: FAIL ("*)        [ "$vrc" -eq 1 ] && got=FAIL ;;
    "S0.5 key-out: KEY-IN ("*)      [ "$vrc" -eq 3 ] && got=KEYIN ;;
  esac
  if [ "$got" = "$2" ]; then pass=$((pass+1)); r=ok; else failn=$((failn+1)); r=WRONG; fi
  printf '%-5s %-44s expect=%s got=%s | %s\n' "$r" "$1" "$2" "$got" "$out"
}
asleep() { printf '2026-11-29T04:27:05Z\nes:     %s\nsecret: %s\nusers:  0 \ncronjob devtenant-refresh-contractor-new suspend=true\n%s\n' "$ES" "$SEC" "$ES"; }

[ -n "${1:-}" ] && t "real key-out dry capture (key out)" PASS 1 "$1"
asleep > "$D/a";                                                   t "synthetic asleep shape" PASS 1 "$D/a"
printf '2026-11-29T04:27:05Z\nes:     2026-10-12T14:49:08Z SecretSynced\nsecret: 2026-10-12T14:49:08Z keys=tls.crt,tls.key,\nusers:  0 \ncronjob devtenant-refresh-contractor-new suspend=true\nexternalsecret.external-secrets.io "atlas-devtenant-build-key" deleted (server dry run)\nrestore manifest: server dry-run ok\n' > "$D/in"
t "key in, dry ok (old rule) -> KEY-IN, not green" KEYIN 0 "$D/in"
# simulated other errors -> FAIL
sed '6s/.*/Error from server (Forbidden): externalsecrets.external-secrets.io "atlas-devtenant-build-key" is forbidden: User cannot delete/' "$D/a" > "$D/f1"; t "other error: Forbidden on dry-run delete" FAIL 1 "$D/f1"
printf '2026-11-29T04:27:05Z\nes:     The connection to the server 172.16.2.240:6443 was refused\nsecret: The connection to the server 172.16.2.240:6443 was refused\n' > "$D/f2"; t "other error: API unreachable (set -e early)" FAIL 1 "$D/f2"
sed '6s/.*/error: context deadline exceeded/' "$D/a" > "$D/f3";   t "other error: timeout on dry-run delete" FAIL 1 "$D/f3"
sed '3s/.*/secret: 2026-10-12T14:49:08Z keys=tls.crt,tls.key,/' "$D/a" > "$D/f4"; t "partial: ES gone, Secret left" FAIL 1 "$D/f4"
sed '4s/.*/users:  1 devtenant-refresh-x/' "$D/a" > "$D/f5";      t "partial: a pod still mounts the key" FAIL 1 "$D/f5"
sed '5s/true/false/' "$D/a" > "$D/f6";                             t "refresh CronJob not suspended" FAIL 1 "$D/f6"
{ asleep; echo 'Warning: something unexpected'; } > "$D/f7";       t "extra line after the asleep shape" FAIL 1 "$D/f7"
t "asleep shape but rc 2" FAIL 2 "$D/a"
t "asleep shape but rc 0" FAIL 0 "$D/a"
sed '1s/.*/not-a-date/' "$D/a" > "$D/f8";                          t "line 1 not a timestamp" FAIL 1 "$D/f8"
printf '2026-11-29T04:27:05Z\nes:     x\nrestore manifest: server dry-run ok\nError from server (InternalError): webhook failed\n' > "$D/f9"; t "rc 0 with an error line" FAIL 0 "$D/f9"
# Argus C1 (X1) and line-ending cases. Decision: the asleep shape must be exactly 6 newline-terminated lines.
{ asleep; printf 'Warning: 7th line without a trailing newline'; } > "$D/x1"; t "X1: 7th line WITHOUT trailing newline" FAIL 1 "$D/x1"
{ asleep; printf '\n'; } > "$D/x2";                                t "extra trailing blank line" FAIL 1 "$D/x2"
asleep | head -c "$(( $(asleep | wc -c) - 1 ))" > "$D/x3";          t "correct 6 lines, missing final newline" FAIL 1 "$D/x3"
asleep | sed 's/$/\r/' > "$D/x4";                                  t "CRLF line endings" FAIL 1 "$D/x4"
: > "$D/x5";                                                       t "empty output" FAIL 1 "$D/x5"
t "missing output file" FAIL 1 "$D/does-not-exist"
sed '4s/.*/users:  0 some-pod/' "$D/a" > "$D/x6";                 t "users 0 followed by a name" FAIL 1 "$D/x6"
sed '2s/.*/es:     Error from server (Forbidden): externalsecrets.external-secrets.io "atlas-devtenant-build-key" is forbidden/' "$D/a" > "$D/x7"; t "Forbidden on the ES get" FAIL 1 "$D/x7"
sed -e '4s/.*/users:  3 a b c/' -e '5s/true/false/' "$D/in" > "$D/x8"; t "X5: key in, users 3, suspend false -> not PASS" KEYIN 0 "$D/x8"
echo "RESULT: $pass ok, $failn wrong (fixtures in $D)"
[ "$failn" -eq 0 ]
