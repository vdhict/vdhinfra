#!/usr/bin/env bash
# G1 row a, final verify: proves ENCRYPTED AT REST on the live volume. READ-ONLY. Safe any time (no window needed).
# Run again after the next scheduled backup and after the IAM rewrite.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); . "$HERE/lib.sh"
require_encrypted_chain
python3 -I "$HERE/atrest.py" --prefix forge-backups/forge-pg/forge-pg-enc1 --control forge-backups/forge-pg/forge-pg --max 60 --iam; r=$?
case $r in 0) pass "forge-pg-enc1 chain sealed and unreadable on disk (positive control valid)";; 2) fail "control/tool error: result does not count";; *) fail "unsealed or readable objects found";; esac
say "INFO  not covered by design: the plaintext chain forge-backups/forge-pg/forge-pg stays readable until the owner decides the purge (row a stays 'partly closed' until then)"
say "INFO  forge-volsync (restic): client-side encrypted, see README section 'True gap'"
say "RESULT: $FAILS failure(s)"; [ "$FAILS" = 0 ]
