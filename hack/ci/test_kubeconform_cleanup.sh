#!/usr/bin/env bash
# tsk-2026-12-21-130: kubeconform.sh leaves no temp copy behind, also when the check fails.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
box="$(mktemp -d "${TMPDIR:-/tmp}/kubeconform-test.XXXXXX")"
trap 'rm -rf "${box}"' EXIT
mkdir -p "${box}/bin" "${box}/tmp" "${box}/repo/kubernetes/main"
echo 'kind: ConfigMap' >"${box}/repo/kubernetes/main/cm.yaml"
# The stub stands in for kubeconform, notes where it ran and fails.
printf '#!/bin/sh\ncat >/dev/null\npwd >"%s"\nexit 1\n' "${box}/ran-in" >"${box}/bin/kubeconform"
chmod +x "${box}/bin/kubeconform"
rc=0
env -u WORK_DIR TMPDIR="${box}/tmp" PATH="${box}/bin:${PATH}" "${here}/kubeconform.sh" "${box}/repo" >/dev/null 2>&1 || rc=$?
[[ "${rc}" -ne 0 ]] || { echo "FAIL the failing check did not fail the script"; exit 1; }
work="$(cat "${box}/ran-in")"
if [[ -e "${work}" ]]; then rm -rf "${work}"; echo "FAIL temp copy left behind after a failing check"; exit 1; fi
echo "ok no temp copy left behind after a failing check"
