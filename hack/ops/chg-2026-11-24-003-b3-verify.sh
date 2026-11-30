#!/usr/bin/env bash
# chg-2026-11-24-003 B3 (v13c wake): read-only signature + label verification of the three images used that night,
# BEFORE anything is applied. Run ONLY by chg-2026-11-24-003-palamedes-read-token-b3.py, which mints a short-lived
# palamedes read:package token, writes it into $DOCKER_CONFIG/config.json (0600) and revokes it right after this exits.
# This script never reads or prints the credential and takes no arguments (so no token can be in its argv); cosign and
# crane pick the credential up from DOCKER_CONFIG. Team yes: Larry 123404 (B3 ok). Token id 15 (pull, ar-012) is NOT used.
# Exit 0 = every check passed; any failure = exit 1 (unchanged).
#
# wq-203 (inc-2026-11-29-001), changes against e9fc485e:
#   - cosign and crane are resolved at the pinned absolute mise install paths (cosign 3.1.4, crane 0.22.1; see
#     .mise.toml and hack/ops/chg-2026-11-24-003-s0-tools-check.sh). A missing binary or a wrong version is its own
#     "FAIL: tool ..." line, no longer indistinguishable from a signature FAIL. COSIGN_BIN / CRANE_BIN override the paths
#     for the offline test only; the log always shows the path and sha256 actually used.
#   - stderr of every cosign/crane call is kept in the log, redacted (Bearer/Basic values, "auth"/token JSON fields,
#     token=/password= query values, JWTs, bare 40-hex strings = Forgejo token shape), prefixed "   stderr| ", followed
#     by "   rc=<n>". stdout of `cosign verify` (the verified payload JSON) stays out of the log as before.
#   - crane calls fail through fail() with a message instead of a bare set -e exit.
set -euo pipefail
: "${DOCKER_CONFIG:?run via the read-token wrapper}"
[ "$#" -eq 0 ] || { echo "FAIL: this script takes no arguments"; exit 1; }
OOB="$HOME/Code/homelab-migration/passkey-point-cosign.pub"
R=forge.bluejungle.net/palamedes
COSIGN_VER=3.1.4
CRANE_VER=0.22.1
COSIGN="${COSIGN_BIN:-$HOME/.local/share/mise/installs/aqua-sigstore-cosign/$COSIGN_VER/cosign}"
CRANE="${CRANE_BIN:-$HOME/.local/share/mise/installs/aqua-google-go-containerregistry/$CRANE_VER/crane}"
fail() { echo "FAIL: $*"; exit 1; }
redact() {
  /usr/bin/perl -pe '
    s/((?:Bearer|Basic)\s+)[A-Za-z0-9._~+\/=-]+/$1\[REDACTED\]/gi;
    s/("(?:auth|identitytoken|registrytoken|password|token)"\s*:\s*")[^"]*"/$1\[REDACTED\]"/gi;
    s/((?:access_token|token|password|secret)=)[^&\s"]+/$1\[REDACTED\]/gi;
    s/\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){1,2}/\[REDACTED-JWT\]/g;
    s/(?<![0-9A-Fa-f])[0-9a-f]{40}(?![0-9A-Fa-f])/\[REDACTED-40HEX\]/g;'
}
# Per-call stdout/stderr files; they never hold the credential (that is only in $DOCKER_CONFIG). Nothing is deleted.
W=$(mktemp -d "${PP_SCRATCH:-${TMPDIR:-/tmp}}/b3-verify-io.XXXXXX")
run() { # run <cmd...>: stdout -> $W/out, stderr -> log (redacted); returns the command's rc
  local rc=0
  "$@" >"$W/out" 2>"$W/err" || rc=$?
  if [ -s "$W/err" ]; then redact <"$W/err" | sed 's/^/   stderr| /'; fi
  echo "   rc=$rc"
  return "$rc"
}

date -u +"start %FT%TZ"
[ -x "$COSIGN" ] || fail "tool cosign not found or not executable at $COSIGN (run S0 tools check)"
[ -x "$CRANE" ] || fail "tool crane not found or not executable at $CRANE (run S0 tools check)"
echo "cosign $COSIGN sha256 $(shasum -a 256 "$COSIGN" | cut -c1-64)"
echo "crane  $CRANE sha256 $(shasum -a 256 "$CRANE" | cut -c1-64)"
run "$COSIGN" version || fail "tool cosign version did not run"
cv=$(sed -n 's/^GitVersion:[[:space:]]*//p' "$W/out")
[ "$cv" = "v$COSIGN_VER" ] || fail "tool cosign version '$cv', want v$COSIGN_VER"
run "$CRANE" version || fail "tool crane version did not run"
kv=$(tr -d '[:space:]' <"$W/out")
[ "$kv" = "$CRANE_VER" ] || fail "tool crane version '$kv', want $CRANE_VER"
echo "tools: cosign $cv, crane $kv"

der=$(openssl pkey -pubin -in "$OOB" -outform DER | shasum -a 256 | cut -c1-64)
echo "OOB key DER sha256 $der"
[ "${der:0:8}" = 6ad2a90a ] || fail "OOB key DER sha256 does not start with 6ad2a90a"

verify() { # <name> <list> <amd64> <arm64> <commit>
  local n=$1 l=$2 a=$3 b=$4 c=$5 d
  for d in "$l" "$a" "$b"; do
    echo "-- cosign verify $n $R/$n@$d"
    run "$COSIGN" verify --key "$OOB" --insecure-ignore-tlog "$R/$n@$d" || fail "cosign verify $n@$d"
    echo "   ok"
  done
  echo "-- cosign verify-attestation --type slsaprovenance1 $n@$l (commit $c)"
  run "$COSIGN" verify-attestation --key "$OOB" --insecure-ignore-tlog --type slsaprovenance1 "$R/$n@$l" \
    || fail "verify-attestation $n@$l"
  jq -r '.payload' "$W/out" | base64 -d | grep -q "$c" || fail "attestation of $n@$l does not name commit $c"
  echo "   ok, attestation names commit $c"
  echo "-- crane manifest $n@$l: platforms"
  run "$CRANE" manifest "$R/$n@$l" || fail "crane manifest $n@$l"
  jq -r '[.manifests[] | select(.platform.os=="linux") | "\(.platform.architecture)=\(.digest)"] | sort | join(" ")' "$W/out" \
    || fail "crane manifest $n@$l is not an image index"
}

# 1 desk-c3b9b59 (W2 pin). Never c72abf6a.
verify passkey-point-dotnet \
  sha256:4ae7bb9aaadbf251697e6739cb47ab60a501d6aa0923232ac1f52c105bd9908d \
  sha256:8d64376af616aa4178e50e55818cf41e2a7f1500cd3f059ba2427f1df1bd0bf0 \
  sha256:0e548608cd5ce2f41c79bc412c29dca6c8b1241fcefcbd961f657fb7ec8322db \
  c3b9b596e467d235ab4082b9c82cf076523b5c30
for d in sha256:8d64376af616aa4178e50e55818cf41e2a7f1500cd3f059ba2427f1df1bd0bf0 sha256:0e548608cd5ce2f41c79bc412c29dca6c8b1241fcefcbd961f657fb7ec8322db; do
  echo "-- crane config passkey-point-dotnet@$d"
  run "$CRANE" config "$R/passkey-point-dotnet@$d" || fail "crane config desk $d"
  cfg=$(cat "$W/out")
  base=$(jq -r '.config.Labels["org.opencontainers.image.base.digest"] // ""' <<<"$cfg")
  user=$(jq -r '.config.User // ""' <<<"$cfg")
  rev=$(jq -r '.config.Labels["org.opencontainers.image.revision"] // ""' <<<"$cfg")
  arch=$(jq -r '.architecture' <<<"$cfg")
  echo "desk $arch $d: base.digest=$base user=$user revision=$rev (Argus C2 / Themis C3)"
  [ "$base" = sha256:407bc1e0203caa0bebb9a6ebe54eed77a701bfc3f1d52280975e2a6e0891c154 ] || fail "desk $d base.digest"
  [ "$user" = 65532 ] || fail "desk $d user"
  [ "$rev" = c3b9b596e467d235ab4082b9c82cf076523b5c30 ] || fail "desk $d revision"
done

# 2 e2e-8f16166 (the e2e-dotnet CronJob image, pin unchanged).
verify passkey-point-e2e \
  sha256:efdda5bc78a2bad9cc7ba066ad2d0e985c683f92e2acc8e2c2b9c6e8bd5e73c7 \
  sha256:13699a166fa76e47a0343cb45f2f7231e21e561d1ea5641b606a64b64dd2a692 \
  sha256:79d886ebfea28bc707255faf6fe0cea47b96465bfa983c6d583c288c240609ec \
  8f16166bf290868d35d8ecf7da7a0787fdf83eeb

# 3 e2e-dce1f1e (demo video B, S6).
verify passkey-point-e2e \
  sha256:cf0837cbd228f53fddb0e7b5c08169fd8511be0cd18b7bd22c99f084b42c63c8 \
  sha256:75cb38aaa267a9c667223860e92e0ea396efbbaa542b6ff18b5ee076ae8fed30 \
  sha256:675c33abd993d13cfefb5991f28b2a895a14082c67980896f0cf203e36004e13 \
  dce1f1e2fff3301eed0213c92be16474c965e6d6

date -u +"end %FT%TZ"
echo "B3 VERIFY: PASS (desk 4ae7bb9a, e2e efdda5bc, demo cf0837cb)"
