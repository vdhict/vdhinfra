#!/usr/bin/env bash
# Throwaway namespace + non-privileged pod (PSA baseline, no hostPath, default caps, RuntimeDefault seccomp).
set -uo pipefail
S="$1"; ev="$2"
eval "$(mise env -s bash -C /Users/sheijden/Code/homelab-migration/vdhinfra 2>/dev/null)"
K=("$(command -v kubectl)" --context admin@vdhinfra-local)
IMAGE="docker.io/library/archlinux:base@sha256:ece6c971fec3c532fd508bce299a446deaf469feecbfe7c353e995bc1a5e7bba"
ns="vdhwslin01-test-qemu-$(date -u +%Y%m%dt%H%M%Sz)"
cleanup() {
  echo "# cleanup $(date -u +%FT%TZ): kubectl delete namespace $ns"
  "${K[@]}" delete namespace "$ns" --wait=true --timeout=300s 2>&1 | sed 's/^/#   /'
  "${K[@]}" get namespace "$ns" -o name >/dev/null 2>&1 && echo "# READBACK FAIL: $ns still present" || echo "# readback: namespace $ns NotFound"
}
trap cleanup EXIT
"${K[@]}" create namespace "$ns" >/dev/null
"${K[@]}" label namespace "$ns" pod-security.kubernetes.io/enforce=baseline vdhict.net/throwaway=true vdhict.net/chg=chg-2026-11-06-005 >/dev/null
"${K[@]}" -n "$ns" apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata: {name: qemu-repro, labels: {vdhict.net/throwaway: "true", vdhict.net/chg: chg-2026-11-06-005}}
spec:
  automountServiceAccountToken: false
  enableServiceLinks: false
  restartPolicy: Never
  activeDeadlineSeconds: 1800
  securityContext: {seccompProfile: {type: RuntimeDefault}}
  containers:
  - name: c
    image: $IMAGE
    command: [sleep, "1700"]
    securityContext: {privileged: false, allowPrivilegeEscalation: true}
    resources: {requests: {cpu: 500m, memory: 1Gi, ephemeral-storage: 2Gi}, limits: {cpu: "2", memory: 2Gi, ephemeral-storage: 4Gi}}
YAML
"${K[@]}" -n "$ns" wait --for=condition=Ready pod/qemu-repro --timeout=300s >/dev/null || { echo "pod not ready"; exit 3; }
echo "# pod $ns/qemu-repro on $("${K[@]}" -n "$ns" get pod qemu-repro -o jsonpath='{.spec.nodeName}'), privileged=false, hostPath none, seccomp RuntimeDefault"
"${K[@]}" -n "$ns" exec -i qemu-repro -- bash -s < "$S/qrepro/in-pod.sh"
echo "# in-pod rc=$?"
