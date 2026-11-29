#!/usr/bin/env bash
# chg-2026-11-24-003 / wq-121: S0.5 key-out rule for the v13c wake preflight (plan addendum 122-wake-plan-v3-addendum).
#
# Why: plan 120 S0.5 said "key-out.sh dry exits 0". While Passkey Point sleeps the build key is OUT, and key-out.sh dry
# then exits 1 on its own `delete externalsecret --dry-run=server` (NotFound), under set -e, BEFORE its restore-manifest
# server dry-run (S0 NO-GO 121-s0-preflight-20261128T221440Z.txt). key-out.sh itself is NOT changed: its sha256 23e507ed
# is a pinned plan input. This wrapper reads the dry-run OUTPUT instead of only the exit code.
#
#   chg-2026-11-24-003-s05-keyout-check.sh run [KEYOUT_SH]       live: runs `KEYOUT_SH dry` (read-only) and classifies
#   chg-2026-11-24-003-s05-keyout-check.sh classify OUTFILE RC   offline: classifies a captured output + exit code (tests)
#
# Verdicts (last line, exit code):
#   S0.5 key-out: PASS (key out)   rc 0  dry rc 1 and the output is EXACTLY the asleep shape (6 lines, below). In `run` mode the
#                                        restore manifest is then also server-dry-run applied, which key-out.sh skipped.
#   S0.5 key-out: KEY-IN (...)     rc 3  dry rc 0 and "restore manifest: server dry-run ok" (the old rule). NOT green for the
#                                        wake preflight (Argus C2, 20261129T043418Z): this branch checks no state lines
#                                        (users, suspend), and S0.2 requires key out. Only "PASS (key out)" is green.
#   S0.5 key-out: FAIL (<reason>)  rc 1  anything else: other errors (Forbidden, connection refused, timeout), partial
#                                        state (ES gone but Secret left, users > 0), CronJob not suspended, extra or missing
#                                        lines, rc not 0/1, key-out.sh hash mismatch.
# Asleep shape (rc 1), line by line:
#   1 <UTC ISO timestamp>
#   2 es:     Error from server (NotFound): externalsecrets.external-secrets.io "atlas-devtenant-build-key" not found
#   3 secret: Error from server (NotFound): secrets "atlas-devtenant-build-key" not found
#   4 users:  0
#   5 cronjob devtenant-refresh-contractor-new suspend=true
#   6 Error from server (NotFound): externalsecrets.external-secrets.io "atlas-devtenant-build-key" not found
# Line count (Argus C1, X1): counted with awk 'END{print NR}', which also counts a last line WITHOUT a newline (wc -l does
# not), and the file must END in a newline. So: a 7th line without a newline = 7 lines = FAIL; an extra trailing blank line
# = 7 lines = FAIL; the correct 6 lines without the final newline = FAIL (kubectl always ends its output with a newline,
# so a missing one means the capture is not what key-out.sh wrote; fail closed).
# Read-only: kubectl get + --dry-run=server only. Never prints Secret data (key-out.sh prints names and key NAMES only).
set -uo pipefail
NS=devtenant-build
NAME=atlas-devtenant-build-key
KEYOUT_SHA256=23e507edcc8ffa5717d567a4e29e644b494ef592dc48642c382321ee55aa433d
ES_NF="Error from server (NotFound): externalsecrets.external-secrets.io \"$NAME\" not found"
SEC_NF="Error from server (NotFound): secrets \"$NAME\" not found"

fail() { echo "S0.5 key-out: FAIL ($1)"; exit 1; }

# classify OUTFILE RC -> prints the verdict; exit 0 PASS (key out) / 1 FAIL / 3 KEY-IN (not green, Argus C2).
classify() {
  local f="$1" rc="$2" n
  [ -r "$f" ] || fail "no output file"
  n=$(awk 'END{print NR}' "$f")
  if [ "$rc" = "0" ]; then
    grep -qxF "restore manifest: server dry-run ok" "$f" || fail "dry rc 0 without 'restore manifest: server dry-run ok'"
    grep -q 'Error from server\|error:\|Unable to connect' "$f" && fail "dry rc 0 but an error line in the output"
    echo "S0.5 key-out: KEY-IN (key in the cluster; NOT green for the wake preflight, Argus C2)"; exit 3
  fi
  [ "$rc" = "1" ] || fail "dry rc $rc (only 0 or 1 is known)"
  [ "$n" = "6" ] || fail "dry rc 1 with $n lines, the asleep shape has 6"
  [ "$(tail -c 1 "$f" | od -An -tx1 | tr -d ' \n')" = "0a" ] || fail "output does not end in a newline"
  sed -n 1p "$f" | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$' || fail "line 1 is not a UTC timestamp"
  [ "$(sed -n 2p "$f")" = "es:     $ES_NF" ]  || fail "line 2: ExternalSecret is not NotFound"
  [ "$(sed -n 3p "$f")" = "secret: $SEC_NF" ] || fail "line 3: Secret is not NotFound"
  sed -n 4p "$f" | grep -qE '^users:  0 *$'      || fail "line 4: pods still mount the key"
  [ "$(sed -n 5p "$f")" = "cronjob devtenant-refresh-contractor-new suspend=true" ] || fail "line 5: refresh CronJob not suspend=true"
  [ "$(sed -n 6p "$f")" = "$ES_NF" ]             || fail "line 6: the dry-run delete failed for another reason than NotFound"
  echo "S0.5 key-out: PASS (key out)"; return 0
}

MODE="${1:?usage: run [KEYOUT_SH] | classify OUTFILE RC}"
case "$MODE" in
  classify)
    classify "${2:?OUTFILE}" "${3:?RC}"
    ;;
  run)
    K="${2:-hack/ops/chg-2026-11-18-001-ar011-key-out.sh}"
    [ "$(shasum -a 256 "$K" | cut -d' ' -f1)" = "$KEYOUT_SHA256" ] || fail "key-out.sh sha256 is not ${KEYOUT_SHA256:0:8}"
    out=$(mktemp "${TMPDIR:-/tmp}/s05-keyout.XXXXXX")
    bash "$K" dry > "$out" 2>&1; rc=$?
    echo "--- key-out.sh dry (sha256 ${KEYOUT_SHA256:0:8}) rc=$rc"; cat "$out"; echo "---"
    verdict=$(classify "$out" "$rc"); vrc=$?
    mv "$out" "$out.done"   # no rm (AGR-121); the temp file only holds names/conditions
    if [ $vrc -ne 0 ]; then echo "$verdict"; [ $vrc -eq 3 ] && exit 3; exit 1; fi
    case "$verdict" in *"(key out)"*)
      # key-out.sh stopped before its restore-manifest check; run the same manifest (taken from the pinned key-out.sh) here.
      awk "/^cat <<'YAML'\$/{f=1;next} /^YAML\$/{f=0} f" "$K" | kubectl apply --dry-run=server -f - >/dev/null 2>&1 \
        || fail "key out, but the restore manifest server dry-run failed"
      echo "restore manifest: server dry-run ok (run by the S0.5 check)"
      ;;
    esac
    echo "$verdict"
    ;;
  *) echo "usage: run [KEYOUT_SH] | classify OUTFILE RC"; exit 2 ;;
esac
