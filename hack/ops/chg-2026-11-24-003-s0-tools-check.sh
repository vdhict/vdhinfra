#!/usr/bin/env bash
# chg-2026-11-24-003 wq-203: S0 tool check for the v13c wake (answers inc-2026-11-29-001: cosign/crane missing on vdhmini01
# made the B3 verify read as a signature FAIL). Read-only, TOKENLESS: it runs with an empty DOCKER_CONFIG, so no registry
# credential exists for it to use or print.
#
#   chg-2026-11-24-003-s0-tools-check.sh [<repo root, to compare the .mise.toml pins (note only)>]
#
# Checks (any failure = "S0 TOOLS: FAIL ..." and exit 1; exit 0 only after the last line "S0 TOOLS: PASS"):
#   T1 cosign and crane exist at the pinned absolute mise install paths (the same paths the B3 verify script uses),
#      their sha256 equals the value recorded at install (wq-203), and `cosign version` / `crane version` give the pins.
#   T2 positive: keyless `cosign verify` of registry.k8s.io/pause@<pinned digest> with the Kubernetes release identity
#      (krel-trust@k8s-releng-prod.iam.gserviceaccount.com, issuer https://accounts.google.com) -> rc 0 AND the
#      certificate-verified line. Proves the binary runs, reaches the registry and the Sigstore trust root.
#   T3 negative: the same image with a wrong identity -> rc != 0 AND cosign's identity-mismatch message. Any other
#      error (network, TUF, registry) is NOT accepted as a good negative.
#   T4 forge reachability without a credential: `crane digest` of the B3 desk list -> rc 0, or the registry's
#      UNAUTHORIZED/DENIED answer. A connect/DNS/TLS error (for example macOS local-network privacy) = FAIL.
# cosign/crane stderr is shown, redacted, under each check. Nothing is written outside a fresh mktemp dir; nothing deleted.
set -euo pipefail

COSIGN_VER=3.1.4
CRANE_VER=0.22.1
COSIGN_SHA=9f9b8cd557cf2e5b3df3373a00baa005a86b02391e3e06dd0ce37b3a1533d3a4   # darwin-arm64, mise aqua install 2026-11-30
CRANE_SHA=712be73700414edb792c9d7dd07315ff6ef1200decd6b2363e4ab834babb302d
COSIGN="$HOME/.local/share/mise/installs/aqua-sigstore-cosign/$COSIGN_VER/cosign"
CRANE="$HOME/.local/share/mise/installs/aqua-google-go-containerregistry/$CRANE_VER/crane"
POS_IMG=registry.k8s.io/pause@sha256:ee6521f290b2168b6e0935a181d4cff9be1ac3f505666ef0e3c98fae8199917a   # pause:3.10
POS_ID=krel-trust@k8s-releng-prod.iam.gserviceaccount.com
POS_ISS=https://accounts.google.com
NEG_ID=not-the-signer@example.invalid
FORGE_REF=forge.bluejungle.net/palamedes/passkey-point-dotnet@sha256:4ae7bb9aaadbf251697e6739cb47ab60a501d6aa0923232ac1f52c105bd9908d

fail() { echo "S0 TOOLS: FAIL ($*)"; exit 1; }
redact() {
  /usr/bin/perl -pe '
    s/((?:Bearer|Basic)\s+)[A-Za-z0-9._~+\/=-]+/$1\[REDACTED\]/gi;
    s/("(?:auth|identitytoken|registrytoken|password|token)"\s*:\s*")[^"]*"/$1\[REDACTED\]"/gi;
    s/((?:access_token|token|password|secret)=)[^&\s"]+/$1\[REDACTED\]/gi;
    s/\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){1,2}/\[REDACTED-JWT\]/g;
    s/(?<![0-9A-Fa-f])[0-9a-f]{40}(?![0-9A-Fa-f])/\[REDACTED-40HEX\]/g;'
}
W=$(mktemp -d "${TMPDIR:-/tmp}/s0-tools.XXXXXX")
mkdir -m 0700 "$W/emptycfg"
# Tokenless by construction: no docker/registry credential and no cosign key material reaches the tools.
unset COSIGN_PASSWORD COSIGN_PRIVATE_KEY COSIGN_KEY REGISTRY_AUTH_FILE GITHUB_TOKEN GH_TOKEN SIGSTORE_ID_TOKEN
export DOCKER_CONFIG="$W/emptycfg"
run() { # run <cmd...>: stdout -> $W/out, stderr -> $W/err (shown redacted); sets RC
  RC=0; "$@" >"$W/out" 2>"$W/err" || RC=$?
  if [ -s "$W/err" ]; then redact <"$W/err" | sed 's/^/   stderr| /'; fi
  echo "   rc=$RC"
}

date -u +"S0 tools check start %FT%TZ on $(hostname -s)"
echo "script sha256 $(shasum -a 256 "$0" | cut -c1-64)"

echo "-- T1 tools present at the pins"
for t in cosign crane; do
  if [ $t = cosign ]; then b=$COSIGN; want=$COSIGN_SHA; else b=$CRANE; want=$CRANE_SHA; fi
  [ -x "$b" ] || fail "T1 $t not found or not executable at $b"
  got=$(shasum -a 256 "$b" | cut -c1-64)
  echo "   $t $b sha256 $got"
  [ "$got" = "$want" ] || fail "T1 $t sha256 $got is not the recorded $want"
done
run "$COSIGN" version
cv=$(sed -n 's/^GitVersion:[[:space:]]*//p' "$W/out")
echo "   cosign GitVersion $cv"
[ "$RC" = 0 ] && [ "$cv" = "v$COSIGN_VER" ] || fail "T1 cosign version '$cv' (rc $RC), want v$COSIGN_VER"
run "$CRANE" version
kv=$(tr -d '[:space:]' <"$W/out")
echo "   crane version $kv"
[ "$RC" = 0 ] && [ "$kv" = "$CRANE_VER" ] || fail "T1 crane version '$kv' (rc $RC), want $CRANE_VER"
if [ -n "${1:-}" ]; then
  for p in "\"aqua:sigstore/cosign\" = \"$COSIGN_VER\"" "\"aqua:google/go-containerregistry\" = \"$CRANE_VER\""; do
    if grep -qF "$p" "$1/.mise.toml"; then echo "   note: $1/.mise.toml has $p"
    else echo "   note: $1/.mise.toml does not have $p (Renovate moved it?); the wake uses the absolute pinned paths above"; fi
  done
fi

echo "-- T2 positive: keyless cosign verify $POS_IMG identity $POS_ID issuer $POS_ISS"
run "$COSIGN" verify --certificate-identity "$POS_ID" --certificate-oidc-issuer "$POS_ISS" "$POS_IMG"
[ "$RC" = 0 ] || fail "T2 positive verify rc $RC"
grep -q 'The code-signing certificate was verified' "$W/err" || fail "T2 rc 0 but no certificate-verified line"
echo "   T2 PASS (signature verified, as expected)"

echo "-- T3 negative: same image, wrong identity $NEG_ID"
run "$COSIGN" verify --certificate-identity "$NEG_ID" --certificate-oidc-issuer "$POS_ISS" "$POS_IMG"
[ "$RC" != 0 ] || fail "T3 negative verify PASSED with a wrong identity"
grep -qi 'none of the expected identities matched' "$W/err" || fail "T3 rc $RC but not an identity mismatch (other error)"
echo "   T3 PASS (verify refused the wrong identity, as expected)"

echo "-- T4 forge registry reachable without a credential: crane digest $FORGE_REF"
run "$CRANE" digest "$FORGE_REF"
if [ "$RC" = 0 ]; then echo "   T4 PASS (anonymous read answered: $(cat "$W/out"))"
elif grep -qE 'UNAUTHORIZED|DENIED' "$W/err"; then echo "   T4 PASS (registry answered UNAUTHORIZED/DENIED: reachable, auth needed)"
else fail "T4 forge not reachable (rc $RC, no registry auth answer)"; fi

date -u +"end %FT%TZ"
echo "S0 TOOLS: PASS (cosign v$COSIGN_VER, crane $CRANE_VER; keyless pos PASS, neg FAIL as expected; forge reachable)"
