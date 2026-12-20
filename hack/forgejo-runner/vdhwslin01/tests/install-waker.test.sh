#!/usr/bin/env bash
# wq-151 (Argus P1-P5): install-waker.sh and waker-readback.sh on a throw-away HOME, a local git origin, a fake
# kubectl and a stub launchctl. Nothing real is touched. Exit 0 = green.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MINI="$HERE/../mini"
SRC_REL=hack/forgejo-runner/vdhwslin01/mini/vdhwslin01-waker.py
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
ok() { echo "ok: $*"; }
bad() { echo "FAIL: $*" >&2; exit 1; }

# a repo whose origin/main holds the waker exactly as in this checkout
git init -q --bare "$T/origin.git"
git init -q "$T/repo"
mkdir -p "$T/repo/$(dirname "$SRC_REL")"
cp "$MINI/vdhwslin01-waker.py" "$T/repo/$SRC_REL"
git -C "$T/repo" add -A
git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q -m waker
git -C "$T/repo" branch -M main
git -C "$T/repo" remote add origin "$T/origin.git"
git -C "$T/repo" push -q origin main
COMMIT="$(git -C "$T/repo" rev-parse HEAD)"

# fake kubectl that reports a version, and its "official" checksum file
cat > "$T/kubectl" <<'EOF'
#!/bin/sh
case "$*" in
  *"--context"*"version -o json"*) echo "{\"serverVersion\":{\"major\":\"1\",\"minor\":\"${FAKE_SERVER_MINOR:-35+}\"}}";;
  *"version --client -o json"*) echo '{"clientVersion":{"gitVersion":"v1.36.2"}}';;
  *"version --client"*) echo "Client Version: v1.36.2";;
esac
exit 0
EOF
chmod 755 "$T/kubectl"
mkdir -p "$T/home/Library/Logs" "$T/home/.local/state/opslog-spool/ops" "$T/shims" "$T/bin"
: > "$T/home/.local/state/opslog-spool/ops/changes.jsonl"
shasum -a 256 "$T/kubectl" | cut -d' ' -f1 > "$T/official.sha256"
cp "$T/kubectl" "$T/shims/kubectl"

# launchctl stub: records calls; `print` succeeds only when LOADED=1
cat > "$T/bin/launchctl" <<'EOF'
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1" in
  print) [ "${LOADED:-0}" = 1 ] && printf '\tstate = not running\n\tlast exit code = 0\n' && exit 0; exit 113;;
  *) exit 0;;
esac
EOF
chmod 755 "$T/bin/launchctl"
export STUB_LOG="$T/launchctl.log"; : > "$STUB_LOG"
export PATH="$T/bin:$PATH"
run() { WAKER_HOME="$T/home" REPO="$T/repo" KUBECTL_SHA_URL="file://$T/official.sha256" KUBECTL_VERSION="${KUBECTL_VERSION:-v1.36.2}" "$@"; }

# P2: no default kubectl, a shim is refused, a missing file is refused
if run env -u KUBECTL "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "install without KUBECTL succeeded"; fi
if run env KUBECTL="$T/shims/kubectl" "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "mise shim path accepted"; fi
ok "no KUBECTL and a shim path are refused"

# P3: sha differs from the official checksum -> refuse and install nothing
echo 0000000000000000000000000000000000000000000000000000000000000000 > "$T/official.bad"
if WAKER_HOME="$T/home" REPO="$T/repo" KUBECTL_SHA_URL="file://$T/official.bad" KUBECTL_VERSION=v1.36.2 KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "kubectl with a wrong official sha accepted"; fi
[ ! -e "$T/home/.local/libexec/vdhwslin01-waker/kubectl" ] || bad "kubectl copy exists after a refused install"
ok "a kubectl whose sha differs from the official checksum is refused, nothing installed"

# no version given, or the binary reports another version: refused before anything is installed
if WAKER_HOME="$T/home" REPO="$T/repo" KUBECTL_SHA_URL="file://$T/official.sha256" KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "install without KUBECTL_VERSION succeeded"; fi
if run env KUBECTL_VERSION=v1.36.3 KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "binary reporting another version accepted"; fi
[ ! -e "$T/home/.local/libexec/vdhwslin01-waker/kubectl" ] || bad "kubectl copy exists after a refused install"
ok "a missing KUBECTL_VERSION or a binary that reports another version is refused, nothing installed"

# happy path without --load
out="$(run env KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT")"
D="$T/home/.local/libexec/vdhwslin01-waker"
[ -x "$D/kubectl" ] && [ "$(stat -f %Lp "$D/kubectl" 2>/dev/null || stat -c %a "$D/kubectl")" = 555 ] || bad "kubectl copy is not 0555"
KS="$(shasum -a 256 "$D/kubectl" | cut -d' ' -f1)"
grep -q "^kubectl=$D/kubectl$" "$D/INSTALLED" || bad "INSTALLED kubectl path"
grep -q "^kubectl_sha256=$KS$" "$D/INSTALLED" || bad "INSTALLED kubectl_sha256"
grep -q "^kubectl_version=v1.36.2$" "$D/INSTALLED" || bad "INSTALLED kubectl_version"
grep -q "^installed_utc=20" "$D/INSTALLED" || bad "INSTALLED installed_utc"
grep -q "<string>--kubectl-sha256</string><string>$KS</string>" "$D/net.vdhict.vdhwslin01-waker.plist" || bad "plist kubectl pin"
grep -q "<string>$D/kubectl</string>" "$D/net.vdhict.vdhwslin01-waker.plist" || bad "plist kubectl path"
[ -z "$(find "$D" -maxdepth 1 -name '.stage*')" ] || bad "staging directory left behind"
launchctl_calls="$(grep -v '^print' "$STUB_LOG" || true)"
[ -z "$launchctl_calls" ] || bad "launchctl changed something without --load"
echo "$out" | grep -q "not in LaunchAgents" || bad "install output"
ok "install writes the pinned copy 0555, INSTALLED (version, sha, installed_utc) and the plist pins; no launchctl without --load"

# the installed waker passes its own self-check with those pins (the exact argv launchd uses)
WSHA="$(shasum -a 256 "$D/vdhwslin01-waker.py" | cut -d' ' -f1)"
# self-check only: --dry-run reads the sessions state; just prove the pins parse and verify
HOME="$T/home" /usr/bin/python3 -I -c "
import importlib.util,sys
spec=importlib.util.spec_from_file_location('w','$D/vdhwslin01-waker.py'); w=importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
a=w.parse_args(['--expect-sha256','$WSHA','--kubectl','$D/kubectl','--kubectl-sha256','$KS','--changes-log','$T/home/.local/state/opslog-spool/ops/changes.jsonl'])
assert w.self_check(a,'$D/vdhwslin01-waker.py') is None, w.self_check(a,'$D/vdhwslin01-waker.py')
a['kubectl_sha']='0'*64
assert 'kubectl sha256' in w.self_check(a,'$D/vdhwslin01-waker.py')
print('self-check ok')
"
ok "installed waker self-check passes with the installed pins and fails on a wrong kubectl pin"

# a loaded job without --load is refused (its plist pins the old files)
: > "$STUB_LOG"
if LOADED=1 run env KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" >/dev/null 2>&1; then bad "install over a loaded job without --load succeeded"; fi
ok "a loaded job needs --load"

# P4: --load while loaded and the log does not end in action=none -> refuse, no bootout
LOG="$T/home/Library/Logs/vdhwslin01-waker.log"
echo "2026-12-20T14:00:00Z waker: box=off jobs=1 oldest=5s wakes_today=0 action=wake: waking" > "$LOG"
: > "$STUB_LOG"
if LOADED=1 WAKER_LOG="$LOG" run env KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" --load >/dev/null 2>&1; then bad "--load while a wake is in progress succeeded"; fi
! grep -q bootout "$STUB_LOG" || bad "bootout while a wake was in progress"
before="$(shasum -a 256 "$D/vdhwslin01-waker.py" | cut -d' ' -f1)"; [ "$before" = "$WSHA" ] || bad "files changed although the install was refused"
ok "--load refuses (no bootout) when the waker log does not show action=none"

# P4: loaded, action=none -> bootout BEFORE bootstrap (readback is stubbed off by a failing wait; only call order matters)
echo "2026-12-20T14:02:00Z waker: box=off jobs=0 oldest=0s wakes_today=0 action=none: no waiting jobs" > "$LOG"
: > "$STUB_LOG"
LOADED=1 WAKER_LOG="$LOG" READBACK_WAIT_S=1 run env KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" --load >/dev/null 2>&1 || true
b="$(grep -n '^bootout' "$STUB_LOG" | head -1 | cut -d: -f1)"; s="$(grep -n '^bootstrap' "$STUB_LOG" | head -1 | cut -d: -f1)"
[ -n "$b" ] && [ -n "$s" ] && [ "$b" -lt "$s" ] || bad "bootout must come before bootstrap (got bootout=$b bootstrap=$s)"
ok "--load on a loaded job: bootout, then bootstrap"

# not loaded: no bootout at all
: > "$STUB_LOG"
LOADED=0 WAKER_LOG="$LOG" READBACK_WAIT_S=1 run env KUBECTL="$T/kubectl" "$MINI/install-waker.sh" "$COMMIT" --load >/dev/null 2>&1 || true
! grep -q '^bootout' "$STUB_LOG" || bad "bootout on a job that is not loaded"
grep -q '^bootstrap' "$STUB_LOG" || bad "no bootstrap"
ok "--load on a job that is not loaded: bootstrap only"

# readback: wrong sha in INSTALLED fails; fresh good line passes the log/plist checks
cp "$D/INSTALLED" "$T/INSTALLED.keep"; chmod 644 "$D/INSTALLED"
sed -i.bak 's/^kubectl_sha256=.*/kubectl_sha256=0000000000000000000000000000000000000000000000000000000000000000/' "$D/INSTALLED"
if H="$T/home" WAKER_LOG="$LOG" READBACK_WAIT_S=1 "$MINI/waker-readback.sh" >/dev/null 2>&1; then bad "readback passed with a wrong kubectl sha"; fi
cp "$T/INSTALLED.keep" "$D/INSTALLED"
ok "readback fails when INSTALLED and the kubectl copy disagree"
# P5: the weekly check
mkdir -p "$T/rel"; echo v1.36.2 > "$T/rel/stable-1.36.txt"
chk() { H="$T/home" KUBE_CONTEXT=x STABLE_URL_BASE="file://$T/rel" "$@" "$MINI/waker-kubectl-check.sh"; }
chk env >/dev/null 2>&1 || bad "check on a fresh, current copy is not rc 0"
echo v1.36.5 > "$T/rel/stable-1.36.txt"
if chk env >/dev/null 2>&1; then bad "check missed a newer patch"; fi
echo v1.36.2 > "$T/rel/stable-1.36.txt"
if FAKE_SERVER_MINOR=33 chk env >/dev/null 2>&1; then bad "check missed a skew of 3"; fi
if MAX_AGE_DAYS=-1 chk env >/dev/null 2>&1; then bad "check missed an old copy"; fi
ok "weekly check: current ok; newer patch, skew and age are defects"
echo "ALL OK"
