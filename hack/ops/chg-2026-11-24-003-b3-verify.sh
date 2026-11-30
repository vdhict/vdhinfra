#!/usr/bin/env bash
# chg-2026-11-24-003 B3 (v13c wake, night 28->29-11): read-only signature + label verification of the three images used that
# night, BEFORE anything is applied. Run ONLY by chg-2026-11-24-003-palamedes-read-token-b3.py, which mints a short-lived
# palamedes read:package token, writes it into $DOCKER_CONFIG/config.json (0600) and revokes it right after this exits.
# This script never reads or prints the credential; cosign and crane pick it up from DOCKER_CONFIG.
# Team yes: Larry 123404 (B3 ok). Token id 15 (pull, ar-012) is NOT used. Exit 0 = every check passed; any failure = exit 1.
set -euo pipefail
: "${DOCKER_CONFIG:?run via the read-token wrapper}"
OOB="$HOME/Code/homelab-migration/passkey-point-cosign.pub"
R=forge.bluejungle.net/palamedes
fail() { echo "FAIL: $*"; exit 1; }

date -u +"start %FT%TZ"
der=$(openssl pkey -pubin -in "$OOB" -outform DER | shasum -a 256 | cut -c1-64)
echo "OOB key DER sha256 $der"
[ "${der:0:8}" = 6ad2a90a ] || fail "OOB key DER sha256 does not start with 6ad2a90a"

verify() { # <name> <list> <amd64> <arm64> <commit>
  local n=$1 l=$2 a=$3 b=$4 c=$5 d out
  for d in "$l" "$a" "$b"; do
    echo "-- cosign verify $n $R/$n@$d"
    cosign verify --key "$OOB" --insecure-ignore-tlog "$R/$n@$d" >/dev/null 2>&1 || fail "cosign verify $n@$d"
    echo "   ok"
  done
  echo "-- cosign verify-attestation --type slsaprovenance1 $n@$l (commit $c)"
  out=$(cosign verify-attestation --key "$OOB" --insecure-ignore-tlog --type slsaprovenance1 "$R/$n@$l" 2>/dev/null) \
    || fail "verify-attestation $n@$l"
  printf '%s\n' "$out" | jq -r '.payload' | base64 -d | grep -q "$c" || fail "attestation of $n@$l does not name commit $c"
  echo "   ok, attestation names commit $c"
  echo "-- crane manifest $n@$l: platforms"
  crane manifest "$R/$n@$l" | jq -r '[.manifests[] | select(.platform.os=="linux") | "\(.platform.architecture)=\(.digest)"] | sort | join(" ")'
}

# 1 desk-c3b9b59 (W2 pin). Never c72abf6a.
verify passkey-point-dotnet \
  sha256:4ae7bb9aaadbf251697e6739cb47ab60a501d6aa0923232ac1f52c105bd9908d \
  sha256:8d64376af616aa4178e50e55818cf41e2a7f1500cd3f059ba2427f1df1bd0bf0 \
  sha256:0e548608cd5ce2f41c79bc412c29dca6c8b1241fcefcbd961f657fb7ec8322db \
  c3b9b596e467d235ab4082b9c82cf076523b5c30
for d in sha256:8d64376af616aa4178e50e55818cf41e2a7f1500cd3f059ba2427f1df1bd0bf0 sha256:0e548608cd5ce2f41c79bc412c29dca6c8b1241fcefcbd961f657fb7ec8322db; do
  cfg=$(crane config "$R/passkey-point-dotnet@$d")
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
