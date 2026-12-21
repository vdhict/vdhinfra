#!/usr/bin/env bash
# Offline test of chg-2026-12-20-ar011-window.sh: stubbed kubectl, key-out, ops and clock. Nothing real is touched.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DRV="$HERE/chg-2026-12-20-ar011-window.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
ok() { echo "ok: $*"; }
bad() { echo "FAIL: $*" >&2; exit 1; }
mkdir -p "$T/bin"

cat > "$T/bin/kubectl" <<'EOF'
#!/bin/bash
echo "$*" >> "$T/kc.log"
case "$*" in
  *"get cronjob"*) echo "${STUB_SUSPEND:-true}";;
  *"get configmap"*) exit 0;;
  *"get externalsecret"*|*"get secret"*) exit "${STUB_KEY_RC:-1}";;
  *"get job -l"*) echo "${STUB_ACTIVE:-}";;
  *"delete job"*) exit 0;;
  *"create configmap"*) exit 0;;
  *"apply -f -"*) y="$(cat)"; if [ -n "${STUB_APPLY_FAIL:-}" ] && grep -q "$STUB_APPLY_FAIL" <<<"$y"; then exit 1; fi; n=$(ls "$T"/applied-* 2>/dev/null | wc -l | tr -d ' '); printf '%s\n' "$y" > "$T/applied-$((n+1)).yaml";;
  *"apply"*) n=$(ls "$T"/applied-* 2>/dev/null | wc -l | tr -d ' '); cat > "$T/applied-$((n+1)).yaml";;
  *"get job"*) case "${STUB_JOB:-ok}" in ok) echo "1,";; hang) echo ",";; *) echo ",1";; esac;;
  *"logs job/"*) all="$*"; m="${all#*job/ar011-}"; m="${m%%-*}"; f="$T/logs.$m"; [ -f "$f" ] && cat "$f" || true;;
esac
exit 0
EOF
cat > "$T/bin/date" <<'EOF'
#!/bin/bash
if [ "${*: -1}" = "+%H" ] && [ -n "${STUB_HOUR:-}" ]; then echo "$STUB_HOUR"; else exec /bin/date "$@"; fi
EOF
cat > "$T/keyout" <<'EOF'
#!/bin/bash
echo "$1" >> "$T/keyout.log"
[ "$1" = restore ] && [ "${STUB_RESTORE_RC:-0}" != 0 ] && exit 1
[ "$1" = remove ] && [ "${STUB_REMOVE_RC:-0}" != 0 ] && exit 1
exit 0
EOF
cat > "$T/ops" <<'EOF'
#!/bin/bash
echo "$*" >> "$T/ops.log"
EOF
chmod 755 "$T/bin/kubectl" "$T/bin/date" "$T/keyout" "$T/ops"
export T PATH="$T/bin:$PATH"
export KUBECTL="$T/bin/kubectl" KEYOUT="$T/keyout" OPS="$T/ops" AR011_STATE_DIR="$T/state" AR011_POLL_S=0 AR011_POLLS=2
export CHG=chg-test-001
echo "// k4 stand-in" > "$T/k4.mjs"; export K4_FILE="$T/k4.mjs"
K4SHA=efd5106f$(printf '0%.0s' $(seq 1 56))
BADSHA=7d850ff5$(printf '0%.0s' $(seq 1 56))
EXP=$(printf 'a%.0s' $(seq 1 64))
readback_log() { printf 'RESULT {"step":"readback","stateSha256":"%s","ok":%s}\nRESULT {"step":"done","mode":"readback","written":0}\n' "$1" "$2" > "$T/logs.readback"; }
reset() { rm -rf "$T/state" "$T"/applied-* "$T/kc.log" "$T/keyout.log" "$T/ops.log"; : > "$T/kc.log"; : > "$T/keyout.log"; : > "$T/ops.log"; unset STUB_JOB STUB_SUSPEND STUB_HOUR STUB_RESTORE_RC STUB_REMOVE_RC STUB_ACTIVE STUB_KEY_RC || true; }
run() { "$DRV" "$@"; }
must_fail() { local why="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$why"; fi; }

# dry
reset; STUB_HOUR=12 run dry >/dev/null
grep -q 'apply --dry-run=server' "$T/kc.log" || bad "dry did not server-dry-run"
[ ! -s "$T/keyout.log" ] || bad "dry touched the key"
grep -q 'create configmap' "$T/kc.log" && bad "dry created a configmap"
ok "dry renders and server-dry-runs only"

# gate
reset; STUB_HOUR=12 must_fail "open outside the night gate" run open
[ ! -s "$T/keyout.log" ] || bad "key restored outside the gate"
STUB_HOUR=04 must_fail "open at 04:00" run open
STUB_HOUR=02 STUB_SUSPEND=false must_fail "open with the CronJob not suspended" run open
[ ! -s "$T/keyout.log" ] || bad "key restored although a precondition failed"
ok "no window outside 00:00-03:59 and none unless the CronJob is suspend=true"

# open, V3 ordering
reset; STUB_HOUR=02 run open >/dev/null
grep -qx restore "$T/keyout.log" || bad "open did not restore the key"
[ -e "$T/state/window" ] || bad "no state"
STUB_HOUR=02 must_fail "second open while a window is open" run open
STUB_HOUR=02 must_fail "cut before the first GET-only step" run step cut --expect "$EXP"
STUB_HOUR=02 must_fail "regrant before the first GET-only step" run step regrant --expect "$EXP"
[ ! -e "$T"/applied-1.yaml ] || bad "a Job was applied before the first GET-only step"
ok "open restores the key; before the first GET-only step no write step is possible (V3)"

# first step shows K4
readback_log "${K4SHA}" true
STUB_HOUR=02 run step readback >/dev/null
F="$(ls "$T"/applied-* | tail -1)"
grep -q 'ttlSecondsAfterFinished' "$F" || bad "no ttl"
grep -v '^ *#' "$F" | grep -q 'passkey-point/connect' && bad "connect label in the Job"; grep -v '^ *#' "$F" | grep -q 'onepassword' && bad "connect host in the Job"
grep -q 'automountServiceAccountToken: false' "$F" || bad "token mounted"
grep -q '@[A-Z0-9]*@' "$F" && bad "placeholder left"
grep -q 'args: \["readback"\]' "$F" || bad "args not readback"
grep -q 'value: "0"' "$F" || bad "K4_REGRANT not 0"
grep -q 'vdhinfra.io/chg: "chg-test-001"' "$F" || bad "chg label"
grep -q 'ar011 readback' "$T/ops.log" || bad "no change-log line for the step"
ok "first step readback accepted at K4 (efd5106f); Job has ttl, no connect, no token, one fixed arg"

# regrant: gate and args
STUB_HOUR=05 must_fail "regrant at 05:00" run step regrant --expect "$EXP"
STUB_HOUR=02 must_fail "regrant with a short sha" run step regrant --expect abc
STUB_HOUR=02 must_fail "regrant without --expect" run step regrant
STUB_HOUR=02 must_fail "unknown mode" run step delete-everything
STUB_HOUR=02 must_fail "cut with a stray argument" run step cut --expect "$EXP" --force
printf 'RESULT {"step":"done","mode":"regrant","written":20}\n' > "$T/logs.regrant"
STUB_HOUR=02 run step regrant --expect "$EXP" >/dev/null
F="$(ls "$T"/applied-* | tail -1)"
grep -q 'args: \["regrant", "--expect", "'"$EXP"'"\]' "$F" || bad "regrant args"
grep -q 'K4_REGRANT' "$F" && grep -q 'value: "1"' "$F" || bad "K4_REGRANT=1 missing on regrant"
printf 'RESULT {"step":"done","mode":"cut","written":20}\n' > "$T/logs.cut"
STUB_HOUR=05 run step cut --expect "$EXP" >/dev/null || bad "cut must be allowed after 04:00 (runbook)"
ok "regrant needs the night gate and a 64-hex --expect; cut may run later; stray arguments are refused"

# 4 hour cap
sed -i.bak 's/^opened_s=.*/opened_s=1/' "$T/state/window"
STUB_HOUR=02 must_fail "step after 4 hours" run step readback
ok "a window older than 4 hours takes no new step"

# close, K4 final readback
sed -i.bak "s/^opened_s=.*/opened_s=$(date -u +%s)/" "$T/state/window"
readback_log "${K4SHA}" true
STUB_HOUR=05 run close >/dev/null
tail -1 "$T/keyout.log" | grep -qx remove || bad "close did not remove the key"
[ ! -e "$T/state/window" ] || bad "state not cleared"
grep -q 'ar011 key out' "$T/ops.log" || bad "no key-out line"
ok "close: final GET-only readback at K4, key out, state cleared, one line per step"

# V3 stop: the first step does not show K4
reset; STUB_HOUR=02 run open >/dev/null
readback_log "${BADSHA}" true
set +e; STUB_HOUR=02 run step readback >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "V3 stop must exit 6, got $rc"
tail -1 "$T/keyout.log" | grep -qx remove || bad "V3 stop did not remove the key"
[ ! -e "$T/state/window" ] || bad "window still open after V3 stop"
grep -q 'V3 stop' "$T/ops.log" || bad "no V3 stop line"
for f in "$T"/applied-*; do grep -q 'args: \["readback"\]' "$f" || bad "something other than the GET-only Job was applied"; done
ok "V3: a first readback that is not K4 stops the window, removes the key, writes nothing"

# a failed Job on the first step is also a stop
reset; STUB_HOUR=02 run open >/dev/null
readback_log "${K4SHA}" true
set +e; STUB_JOB=failed STUB_HOUR=02 run step readback >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "failed first Job must stop (rc 6), got $rc"
ok "a failed first Job stops the window"

# key restore failure: key removed, no window
reset; set +e; STUB_RESTORE_RC=1 STUB_HOUR=02 run open >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "restore failure rc"
tail -1 "$T/keyout.log" | grep -qx remove || bad "key not removed after a failed restore"
[ ! -e "$T/state/window" ] || bad "window open after failed restore"
ok "a failed key restore removes the key and opens no window"

# close with a non-K4 final readback: key still removed, rc 6
reset; STUB_HOUR=02 run open >/dev/null
readback_log "${K4SHA}" true; STUB_HOUR=02 run step readback >/dev/null
readback_log "${BADSHA}" true
set +e; STUB_HOUR=02 run close >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "close with non-K4 must exit 6"
tail -1 "$T/keyout.log" | grep -qx remove || bad "key not removed on a bad final readback"
ok "close removes the key even when the final readback is not K4 (exit 6, incident)"
# first step must also be clean: written != 0 or a refused line is a stop
reset; STUB_HOUR=02 run open >/dev/null
printf 'RESULT {"step":"readback","stateSha256":"%s","ok":true}\nRESULT {"step":"done","mode":"readback","written":3}\n' "$K4SHA" > "$T/logs.readback"
set +e; STUB_HOUR=02 run step readback >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "a first step that reports written>0 must stop, got rc $rc"
reset; STUB_HOUR=02 run open >/dev/null
printf 'RESULT {"refused":"something"}\nRESULT {"step":"readback","stateSha256":"%s","ok":true}\nRESULT {"step":"done","mode":"readback","written":0}\n' "$K4SHA" > "$T/logs.readback"
set +e; STUB_HOUR=02 run step readback >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "a first step with a refused line must stop, got rc $rc"
ok "the first step must be clean: written 0, no refused or failed line"

# no step that could end after the 4 hours
reset; STUB_HOUR=02 run open >/dev/null
sed -i.bak "s/^opened_s=.*/opened_s=$(( $(date -u +%s) - 13500 ))/" "$T/state/window"
readback_log "$K4SHA" true
STUB_HOUR=02 must_fail "a step at 225 min (a 25 min Job could end after 4 h)" run step readback
ok "a step that could outlive the 4 hours is not started"

# reap: expired window closed with the key out; key without a window removed; nothing otherwise
sed -i.bak "s/^opened_s=.*/opened_s=1/" "$T/state/window"
readback_log "$K4SHA" true
STUB_HOUR=09 run reap >/dev/null
tail -1 "$T/keyout.log" | grep -qx remove || bad "reap did not remove the key of an expired window"
[ ! -e "$T/state/window" ] || bad "expired window state remains after reap"
reset; STUB_KEY_RC=0 STUB_HOUR=09 run reap >/dev/null
tail -1 "$T/keyout.log" | grep -qx remove || bad "reap did not remove a key that sits without a window"
reset; STUB_HOUR=09 run reap >/dev/null
[ ! -s "$T/keyout.log" ] || bad "reap touched the key although there was nothing to do"
reset; STUB_HOUR=02 run open >/dev/null
STUB_HOUR=02 run reap >/dev/null
[ "$(grep -c '^remove' "$T/keyout.log")" = 0 ] || bad "reap closed a window that is still within 4 h"
ok "reap: expired window closed, orphan key removed, young window and clean state left alone"

# close deletes still-active window Jobs, and a failed key removal keeps the state
reset; STUB_HOUR=02 run open >/dev/null
readback_log "$K4SHA" true; STUB_HOUR=02 run step readback >/dev/null
STUB_ACTIVE=ar011-cut-001122 STUB_HOUR=02 run close >/dev/null
grep -q 'delete job ar011-cut-001122' "$T/kc.log" || bad "close did not delete the still-active Job"
reset; STUB_HOUR=02 run open >/dev/null
readback_log "$K4SHA" true; STUB_HOUR=02 run step readback >/dev/null
set +e; STUB_REMOVE_RC=1 STUB_HOUR=02 run close >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] || bad "failed key removal must exit 6"
[ -e "$T/state/window" ] || bad "state dropped although the key removal failed"
STUB_HOUR=02 run close >/dev/null
[ ! -e "$T/state/window" ] || bad "second close did not finish"
ok "close stops active Jobs; a failed key removal keeps the window so close can run again"

# one command at a time
# W3: the lock is a flock on fd 9; SIGKILL or power loss of the holder frees it, a live holder (or its orphan) blocks
holdlock() { ( exec 9>>"$T/state/lock"; python3 -I -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)'; exec sleep 30 ) & HOLD=$!; sleep 0.5; }
reset; mkdir -p "$T/state"; holdlock
STUB_HOUR=02 must_fail "open while a live holder has the lock" run open
must_fail "close while a live holder has the lock" run close
must_fail "reap while a live holder has the lock" run reap
kill -9 "$HOLD"; wait "$HOLD" 2>/dev/null || true; sleep 0.3
STUB_KEY_RC=1 run reap >/dev/null 2>&1 || bad "reap refused after the holder was SIGKILLed"
ok "a live holder blocks open, close and reap; once it is SIGKILLed they run again"
# a real driver killed with SIGKILL while a child still runs: the child (inherits fd 9) keeps the lock, then it frees
reset; mkdir -p "$T/state"
cat > "$T/bin/kubectl-slow" <<'EOS'
#!/bin/bash
echo $$ > "$T/slow.pid"
exec sleep 30
EOS
chmod 755 "$T/bin/kubectl-slow"
KUBECTL="$T/bin/kubectl-slow" "$DRV" reap >/dev/null 2>&1 &
HP=$!
for _ in $(seq 1 50); do [ -s "$T/slow.pid" ] && break; sleep 0.1; done
[ -s "$T/slow.pid" ] || bad "the driver never took the lock"
kill -9 "$HP"; wait "$HP" 2>/dev/null || true
must_fail "reap while an orphaned child of the killed driver still runs" run reap
kill "$(cat "$T/slow.pid")" 2>/dev/null || true
sleep 0.5
STUB_KEY_RC=0 run reap > "$T/reap.out" 2>&1 || bad "reap refused after the killed driver and its child were gone"
grep -qx remove "$T/keyout.log" || bad "reap did not remove the key after the killed holder"
ok "reap recovers from a SIGKILLed driver (key removed); its orphan keeps the lock until it exits"
# close recovers a window whose driver was killed
reset; STUB_HOUR=02 run open >/dev/null
echo 99999 > "$T/state/lock"
STUB_HOUR=02 run close >/dev/null 2>&1 || bad "close refused although no process holds the lock"
[ ! -e "$T/state/window" ] || bad "close left the window"
grep -qx remove "$T/keyout.log" || bad "close did not remove the key"
ok "close recovers from a lock file left behind by a dead holder"

# ---- link-owners step (window-link-owners): off by default, digest only, same gates as regrant ----
IMG=forge.bluejungle.net/palamedes/passkey-point-devtenant@sha256:$(printf 'b%.0s' $(seq 1 64))
LCHG=chg-2026-12-27-001
PSHA=$(printf 'c%.0s' $(seq 1 64))
ev_dry() { printf 'window-evidence {"step":"link-owners","mode":"dry-run","window":"%s","planSha256":"%s","links":3,"result":"dry-run ok","exit":%s}\n' "$LCHG" "$PSHA" "${1:-0}" > "$T/logs.lo"; }
ev_write() { printf 'window-evidence {"step":"link-owners","mode":"write","window":"%s","planSha256":"%s","links":3,"written":3,"result":"written, read back clean","exit":%s}\n' "$LCHG" "$PSHA" "${1:-0}" > "$T/logs.lo"; }
newwin() { reset; export CHG=$LCHG; STUB_HOUR=02 run open >/dev/null; readback_log "$K4SHA" true; STUB_HOUR=02 run step readback >/dev/null; }

# off by default: unset digest refuses both steps, even inside a valid window
newwin
unset LINK_OWNERS_IMAGE
n0=$(ls "$T"/applied-* | wc -l | tr -d ' ')
STUB_HOUR=02 must_fail "link-owners-dry without LINK_OWNERS_IMAGE" run step link-owners-dry
STUB_HOUR=02 must_fail "link-owners without LINK_OWNERS_IMAGE" run step link-owners --plan-sha "$PSHA" --expect-links 3
n=$(ls "$T"/applied-* 2>/dev/null | wc -l | tr -d ' '); [ "$n" = "$n0" ] || bad "a Job was applied while link-owners is off"
ok "link-owners is off while LINK_OWNERS_IMAGE is unset (no Job applied)"

# a tag or a foreign repo is not a digest
for bad_img in "forge.bluejungle.net/palamedes/passkey-point-devtenant:latest" "forge.bluejungle.net/palamedes/passkey-point-devtenant@sha256:abc" "evil.example/x@sha256:$(printf 'b%.0s' $(seq 1 64))"; do
  LINK_OWNERS_IMAGE="$bad_img" STUB_HOUR=02 must_fail "image '$bad_img' accepted" run step link-owners-dry
done
ok "only <repo>@sha256:<64 hex> is accepted as the image, never a tag"

# V3: never the first step
reset; export CHG=$LCHG; STUB_HOUR=02 run open >/dev/null
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "link-owners-dry before the first readback" run step link-owners-dry
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "link-owners before the first readback" run step link-owners --plan-sha "$PSHA" --expect-links 3
ok "link-owners steps are refused before the first GET-only readback (V3)"

# CHG form
newwin; CHG=chg-test-001 LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "bad CHG id" run step link-owners-dry
ok "link-owners needs a CHG id of the form chg-YYYY-MM-DD-NNN"

# dry run: renders digest, command, window id, no write flags; stores plan
newwin; ev_dry 0
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "unknown flag" run step link-owners-dry --config x
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write flags on the dry step" run step link-owners-dry --plan-sha "$PSHA"
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "bad expect-ids" run step link-owners-dry --expect-ids 'a,b;rm'
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners-dry --expect-count 3 >/dev/null
F="$(ls "$T"/applied-* | tail -1)"
grep -q "image: \"$IMG\"" "$F" || bad "image digest not rendered"
grep -q 'command: \[node, infra/devtenant/devtenant.ts, window-link-owners\]' "$F" || bad "command"
grep -q 'args: \["--window-id", "'"$LCHG"'", "--expect-count", "3"\]' "$F" || bad "dry args: $(grep 'args:' "$F")"
grep -q -- '--yes' "$F" && bad "dry run carries --yes"
grep -v '^ *#' "$F" | grep -q 'passkey-point/connect' && bad "connect label"
grep -q 'automountServiceAccountToken: false' "$F" || bad "token mounted"
grep -q 'vdhinfra.io/ar011-window: "true"' "$F" || bad "window label (close must find the Job)"
grep -q '@[A-Z0-9]*@' "$F" && bad "placeholder left"
grep -q 'ar011 link-owners-dry' "$T/ops.log" || bad "no change-log line"
[ "$(sed -n 's/^lo_plan=//p' "$T/state/window")" = "$PSHA" ] || bad "plan sha not stored"
[ "$(sed -n 's/^lo_links=//p' "$T/state/window")" = 3 ] || bad "link count not stored"
ok "link-owners-dry: digest-pinned Job, window-link-owners without --yes, plan sha and count stored, logged"

# write gates
ev_write 0
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=05 must_fail "write at 05:00" run step link-owners --plan-sha "$PSHA" --expect-links 3
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write without plan sha" run step link-owners --expect-links 3
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write without expect-links" run step link-owners --plan-sha "$PSHA"
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write with a plan sha the dry run did not store" run step link-owners --plan-sha "$(printf 'd%.0s' $(seq 1 64))" --expect-links 3
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write with another link count" run step link-owners --plan-sha "$PSHA" --expect-links 4
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "write with a short sha" run step link-owners --plan-sha abc --expect-links 3
LINK_OWNERS_IMAGE="$IMG" STUB_SUSPEND=false STUB_HOUR=02 must_fail "write with the CronJob not suspended" run step link-owners --plan-sha "$PSHA" --expect-links 3
before=$(ls "$T"/applied-* | wc -l)
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners --plan-sha "$PSHA" --expect-links 3 --expect-ids 11111111-2222-3333-4444-555555555555 >/dev/null
F="$(ls "$T"/applied-* | tail -1)"
grep -q 'args: \["--window-id", "'"$LCHG"'", "--yes", "--plan-sha256", "'"$PSHA"'", "--expect-links", "3", "--expect-ids", "11111111-2222-3333-4444-555555555555"\]' "$F" || bad "write args: $(grep 'args:' "$F")"
[ "$(sed -n 's/^wrote=//p' "$T/state/window")" = 1 ] || bad "wrote flag not set"
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 must_fail "second write with the same plan (plan used up)" run step link-owners --plan-sha "$PSHA" --expect-links 3
ok "link-owners write: night gate, CronJob suspended, plan-sha and count from this window's dry run, --yes only then; plan is single use"

# every failure of a link-owners step closes the window itself: exit 6, logged, final readback, key out, window gone
key_out() { tail -1 "$T/keyout.log" | grep -qx remove || bad "$1: the key was not removed"; [ ! -e "$T/state/window" ] || bad "$1: the window is still open"; }
lo6() { local why="$1" rc; shift; set +e; "$@" >/dev/null 2>&1; rc=$?; set -e; [ "$rc" = 6 ] || bad "$why must stop (6), got $rc"; key_out "$why"; }
newwin; ev_dry 0; LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners-dry >/dev/null
ev_write 2
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 lo6 "evidence exit 2" run step link-owners --plan-sha "$PSHA" --expect-links 3
grep -q 'ar011 link-owners' "$T/ops.log" || bad "failure not logged"
grep 'ar011 link-owners"' "$T/ops.log" | tail -1 | grep -q '"written":"3"' || bad "the number of links written is not in the change log"
grep -q 'ar011 final readback' "$T/ops.log" || bad "no final readback after a failed link-owners"
newwin; ev_dry 0
STUB_JOB=failed LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 lo6 "a failed dry Job" run step link-owners-dry
newwin; ev_dry 0
STUB_JOB=hang LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 lo6 "a hung dry Job" run step link-owners-dry
newwin; ev_dry 0; LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners-dry >/dev/null
STUB_APPLY_FAIL=ar011-lo-write LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 lo6 "a Job that cannot be created" run step link-owners --plan-sha "$PSHA" --expect-links 3
newwin; rm -f "$T/logs.lo"
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 lo6 "a dry Job without evidence" run step link-owners-dry
newwin; ev_dry 1
set +e; STUB_REMOVE_RC=1 LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners-dry >/dev/null 2>&1; rc=$?; set -e
[ "$rc" = 6 ] && [ -e "$T/state/window" ] || bad "a failed key removal must keep the window open for a second close (rc $rc)"
ok "a refused, failed, hung or uncreatable link-owners Job closes the window itself: exit 6, logged, key out"

reset; CHG='chg-x|e id' STUB_HOUR=12 must_fail "dry with a malformed CHG" run dry
ok "dry refuses a malformed CHG"

# evidence is parsed as fixed fields only: free text in the result never reaches the change log unsanitized
newwin
printf 'window-evidence {"mode":"dry-run","planSha256":"%s","links":1,"result":"x\\"y|$(id)","exit":0}\n' "$PSHA" > "$T/logs.lo"
LINK_OWNERS_IMAGE="$IMG" STUB_HOUR=02 run step link-owners-dry >/dev/null
grep -q '\$(' "$T/ops.log" && bad "unsanitized text in the change log"
ok "evidence free text is sanitized before it reaches the change log"

# dry check with the image set renders the link-owners template too; without it says off
reset; export CHG=$LCHG
out="$(STUB_HOUR=12 LINK_OWNERS_IMAGE="$IMG" run dry 2>&1)" || bad "dry with the image failed"
grep -q 'link-owners template also accepted' <<<"$out" || bad "dry did not check the link-owners template"
out="$(STUB_HOUR=12 run dry 2>&1)" || bad "dry failed"
grep -q 'link-owners step is off' <<<"$out" || bad "dry did not say the step is off"
ok "dry checks the link-owners template only when the digest is set, and says so when off"

echo "ALL OK"
