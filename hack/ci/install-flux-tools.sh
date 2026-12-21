#!/usr/bin/env bash
# Install flux and kustomize for hack/ci/flux-substitute-check.py, checksum-verified (linux amd64, CI only).
# Same versions as .mise.toml; the sums come from the checksum file of each release. Usage: install-flux-tools.sh DIR
set -euo pipefail
FLUX_VERSION=2.9.6
FLUX_SHA256=b4d22673e9246cbd628881f1a9ef3b090085dced291e42d804555cee8e8d42c5
KUSTOMIZE_VERSION=5.7.1
KUSTOMIZE_SHA256=ea375e7372f9aa029129d4b2d16c66b7750b7f1213c4f66f910d981c895818d8
dir=$1
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$dir"

get() { # binary, sha256, url
  curl -fsSL --retry 3 --max-time 60 -o "$work/$1.tgz" "$3"
  echo "$2  $work/$1.tgz" | sha256sum -c -
  tar -xzf "$work/$1.tgz" -C "$dir" "$1"
}
get flux "$FLUX_SHA256" "https://github.com/fluxcd/flux2/releases/download/v${FLUX_VERSION}/flux_${FLUX_VERSION}_linux_amd64.tar.gz"
get kustomize "$KUSTOMIZE_SHA256" "https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_linux_amd64.tar.gz"
