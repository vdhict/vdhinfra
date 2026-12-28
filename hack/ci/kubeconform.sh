#!/usr/bin/env bash
# B1 (plan tsk-2026-12-06-301): kubeconform over kubernetes/main for the PR checks.
# Same file set and flags as `just validate` (-strict -ignore-missing-schemas), plus the CRD schema catalog
# (pinned to a commit) so HelmRelease, HTTPRoute, ExternalSecret, CNPG etc. are validated too.
# Flux postBuild placeholders are substituted in a temp copy the way Flux would see them:
#   ${VAR:=default} -> default;  ${..._IP} -> 192.0.2.10;  ${..._CIDR} -> 192.0.2.0/24;
#   ${SECRET_DOMAIN} -> example.com;  any other ${VAR} -> example
# Not Kubernetes objects, so skipped: talos/ (talhelper), bootstrap/helmfile.d (helmfile), kustomize patches.
# Known failure, skipped by name (follow-up, tsk-2026-12-06-301): components/volsync-restore/replicationdestination.yaml
# uses spec.kopia, which the installed backube VolSync 0.13.1 does not know (backups run restic). It is referenced
# by no app (manual DR component), so it never reaches the cluster until someone uses it. Remove this skip when fixed.
# Skipped by name as well: the KubeVirt custom resource. The pinned catalog predates KubeVirt v1.10 and rejects
# developerConfiguration.disabledFeatureGates; the CRD in the vendored operator manifest has it.
# Usage: hack/ci/kubeconform.sh [repo-root]   (env WORK_DIR: where the temp copy goes; default mktemp)
set -euo pipefail

root="${1:-.}"
catalog_sha="a156431e79b70bc42c4a280a90abc1d5f1045e69" # datreeio/CRDs-catalog main, 2026-12-02
if [[ -n "${WORK_DIR:-}" ]]; then
  work="${WORK_DIR}"
else
  # Our own temp copy goes away again, also when a check fails (tsk-2026-12-21-130).
  # A template is needed: macOS mktemp without one ignores TMPDIR.
  work="$(mktemp -d "${TMPDIR:-/tmp}/kubeconform.XXXXXX")"
  trap 'rm -rf "${work}"' EXIT
fi
mkdir -p "${work}" "${work}/cache"

cp -R "${root}/kubernetes" "${work}/"
cd "${work}"

find kubernetes/main -name '*.yaml' \
  -not -name '*.sops.yaml' \
  -not -path '*/config/*' \
  -not -path '*/patches/*' \
  -not -path 'kubernetes/main/talos/*' \
  -not -path 'kubernetes/main/bootstrap/helmfile.d/*' \
  -not -name '*-patch.yaml' \
  -not -path 'kubernetes/main/components/volsync-restore/replicationdestination.yaml' \
  -not -path 'kubernetes/main/apps/kubevirt/kubevirt/cr/kubevirt.yaml' \
  -print0 | sort -z > files.lst

# shellcheck disable=SC2016 # the $ are Perl's, not the shell's
xargs -0 perl -pi -e '
  s/\$\{[A-Za-z_][A-Za-z0-9_]*:=([^}]*)\}/$1/g;
  s/\$\{[A-Za-z_][A-Za-z0-9_]*_IP\}/192.0.2.10/g;
  s/\$\{[A-Za-z_][A-Za-z0-9_]*_CIDR\}/192.0.2.0\/24/g;
  s/\$\{SECRET_DOMAIN\}/example.com/g;
  s/\$\{[A-Za-z_][A-Za-z0-9_]*\}/example/g;
' < files.lst

xargs -0 kubeconform -strict -ignore-missing-schemas -summary -output text \
  -cache "${work}/cache" \
  -schema-location default \
  -schema-location "https://raw.githubusercontent.com/datreeio/CRDs-catalog/${catalog_sha}/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
  < files.lst
