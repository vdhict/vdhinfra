#!/usr/bin/env bash
# Offline tests for chg-2026-11-24-003-b3-verify.sh (wq-203) plus one fail-closed case of the S0 tools check.
# No registry, no token: cosign and crane are stubs (COSIGN_BIN / CRANE_BIN), DOCKER_CONFIG is an empty dir.
# The "secret" strings the stubs print on stderr are random values made here; they must never reach the log.
# Fixtures go to a mktemp dir; nothing is deleted (AGR-121).
set -uo pipefail
H="$(cd "$(dirname "$0")" && pwd)"
V="$H/chg-2026-11-24-003-b3-verify.sh"
S0="$H/chg-2026-11-24-003-s0-tools-check.sh"
D=$(mktemp -d "${TMPDIR:-/tmp}/b3-verify-test.XXXXXX")
mkdir -m 0700 "$D/cfg" "$D/emptyhome"
FAKE40=$(openssl rand -hex 20)
FAKEB64=$(openssl rand -base64 30 | tr -d '\n')
export FAKE40 FAKEB64

cat >"$D/cosign" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  version) echo "GitVersion:    ${STUB_COSIGN_VER:-v3.1.4}"; exit 0 ;;
  verify)
    if [ "${STUB_SIG:-ok}" = ok ]; then echo '[{"critical":{}}]'; echo "Verification for $* -- checks performed (stub)" >&2; exit 0; fi
    echo "GET https://forge.example/v2/token?scope=x&access_token=$FAKE40 Authorization: Bearer $FAKE40" >&2
    echo "debug config {\"auth\":\"$FAKEB64\"} Basic $FAKEB64" >&2
    echo "Error: no matching signatures: invalid signature when validating ASN.1 encoded signature" >&2
    exit 1 ;;
  verify-attestation)
    p=$(printf 'subject c3b9b596e467d235ab4082b9c82cf076523b5c30 8f16166bf290868d35d8ecf7da7a0787fdf83eeb dce1f1e2fff3301eed0213c92be16474c965e6d6' | base64 | tr -d '\n')
    echo "{\"payloadType\":\"application/vnd.in-toto+json\",\"payload\":\"$p\"}"; echo "Verification for attestation (stub)" >&2; exit 0 ;;
esac
exit 2
EOF
cat >"$D/crane" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  version) echo "${STUB_CRANE_VER:-0.22.1}"; exit 0 ;;
  manifest)
    if [ "${STUB_CRANE:-ok}" != ok ]; then echo "Error: GET https://forge.example/v2/x: UNAUTHORIZED: token=$FAKE40" >&2; exit 1; fi
    echo '{"manifests":[{"digest":"sha256:aa","platform":{"os":"linux","architecture":"amd64"}},{"digest":"sha256:bb","platform":{"os":"linux","architecture":"arm64"}}]}' ;;
  config)
    echo '{"architecture":"amd64","config":{"User":"65532","Labels":{"org.opencontainers.image.base.digest":"sha256:407bc1e0203caa0bebb9a6ebe54eed77a701bfc3f1d52280975e2a6e0891c154","org.opencontainers.image.revision":"c3b9b596e467d235ab4082b9c82cf076523b5c30"}}}' ;;
  *) exit 2 ;;
esac
EOF
chmod 755 "$D/cosign" "$D/crane"

pass=0; wrong=0; n=0
t() { # name want_rc must_have_line [extra env...]; runs the verify, then checks rc, the line, and the absence of secrets
  local name=$1 want=$2 have=$3; shift 3; n=$((n+1))
  local log="$D/log-$n" rc r=ok why=""
  env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin TMPDIR="$D" DOCKER_CONFIG="$D/cfg" \
    COSIGN_BIN="$D/cosign" CRANE_BIN="$D/crane" FAKE40="$FAKE40" FAKEB64="$FAKEB64" "$@" bash "$V" >"$log" 2>&1
  rc=$?
  [ "$rc" = "$want" ] || { r=WRONG; why="rc $rc"; }
  grep -qF -- "$have" "$log" || { r=WRONG; why="$why; missing '$have'"; }
  if grep -qF -e "$FAKE40" -e "$FAKEB64" "$log"; then r=WRONG; why="$why; SECRET IN LOG"; fi
  [ $r = ok ] && pass=$((pass+1)) || wrong=$((wrong+1))
  printf '%-5s %-52s want rc=%s got rc=%s %s\n' "$r" "$name" "$want" "$rc" "$why"
}

t "all stubs pass -> PASS, exit 0"                0 "B3 VERIFY: PASS"
t "stub cosign stderr kept in log on PASS"        0 "   stderr| Verification for verify --key"
t "bad signature -> exit 1, FAIL line"            1 "FAIL: cosign verify passkey-point-dotnet@sha256:4ae7bb9a" STUB_SIG=bad
t "bad signature -> cosign error kept in log"     1 "   stderr| Error: no matching signatures: invalid signature" STUB_SIG=bad
t "bad signature -> token/Bearer redacted"        1 "Bearer [REDACTED]" STUB_SIG=bad
t "bad signature -> auth JSON + Basic redacted"   1 '{"auth":"[REDACTED]"} Basic [REDACTED]' STUB_SIG=bad
t "bad signature -> cosign rc recorded"           1 "   rc=1" STUB_SIG=bad
t "crane manifest error -> exit 1, stderr kept"   1 "FAIL: crane manifest passkey-point-dotnet" STUB_CRANE=bad
t "crane error -> token= value redacted"          1 "token=[REDACTED]" STUB_CRANE=bad
t "cosign missing -> tool FAIL, not a sig FAIL"   1 "FAIL: tool cosign not found" COSIGN_BIN="$D/nope"
t "crane missing -> tool FAIL"                    1 "FAIL: tool crane not found" CRANE_BIN="$D/nope"
t "cosign wrong version -> tool FAIL"             1 "FAIL: tool cosign version 'v3.1.3'" STUB_COSIGN_VER=v3.1.3
t "crane wrong version -> tool FAIL"              1 "FAIL: tool crane version '0.21.9'" STUB_CRANE_VER=0.21.9

# no DOCKER_CONFIG -> refuses before any tool runs (non-zero)
n=$((n+1)); env -i HOME="$HOME" PATH=/usr/bin:/bin bash "$V" >"$D/log-$n" 2>&1; rc=$?
if [ "$rc" != 0 ] && grep -q "run via the read-token wrapper" "$D/log-$n"; then pass=$((pass+1)); r=ok; else wrong=$((wrong+1)); r=WRONG; fi
printf '%-5s %-52s got rc=%s\n' "$r" "no DOCKER_CONFIG -> refuses" "$rc"
# an argument (where a token could leak via argv) -> refuses
n=$((n+1)); env -i HOME="$HOME" PATH=/usr/bin:/bin DOCKER_CONFIG="$D/cfg" bash "$V" x >"$D/log-$n" 2>&1; rc=$?
if [ "$rc" = 1 ] && grep -q "takes no arguments" "$D/log-$n"; then pass=$((pass+1)); r=ok; else wrong=$((wrong+1)); r=WRONG; fi
printf '%-5s %-52s got rc=%s\n' "$r" "argument given -> refuses" "$rc"
# S0 fails closed when the pinned binaries are absent (HOME without mise installs); no network reached
n=$((n+1)); env -i HOME="$D/emptyhome" PATH=/usr/bin:/bin TMPDIR="$D" bash "$S0" >"$D/log-$n" 2>&1; rc=$?
if [ "$rc" = 1 ] && grep -q "S0 TOOLS: FAIL (T1 cosign not found" "$D/log-$n" && ! grep -q "S0 TOOLS: PASS" "$D/log-$n"; then pass=$((pass+1)); r=ok; else wrong=$((wrong+1)); r=WRONG; fi
printf '%-5s %-52s got rc=%s\n' "$r" "S0: pinned tools absent -> FAIL closed" "$rc"

echo "RESULT: $pass ok, $wrong wrong (logs in $D)"
[ "$wrong" -eq 0 ]
