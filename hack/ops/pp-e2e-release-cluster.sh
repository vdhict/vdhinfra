#!/usr/bin/env bash
# Sign the Passkey Point E2E harness image on the cluster (namespace pp-release, AGR-087; wq-454, tsk-2026-11-17-110).
#   hack/ops/pp-e2e-release-cluster.sh <index-digest> <full-source-commit> <tools-ref> <base-ref> <suffix> <dry|release> \
#       [--started ISO --finished ISO] [--builder-podman-version V]
# <index-digest>  sha256:<64 hex> the build stage pushed as forge.bluejungle.net/vdhict/passkey-point-e2e:<suffix>-unverified
# <tools-ref>     a commit on the forge main of passkey-point; cosign.pub and the signing config come from it (pinned hashes)
# <base-ref>      docker.io/library/node@sha256:<hex>, the base the Containerfile pins
# <suffix>        the release tag after verify, e.g. e2e-6efcbe2
# The script is e2e-sign.sh from the pp-release-script ConfigMap (kubernetes/main/apps/pp-release/scripts/). Logs to stdout.
set -euo pipefail
DIGEST=${1:?index digest}; COMMIT=${2:?full source commit}; TOOLS_REF=${3:?tools ref}; BASE=${4:?base ref}; SUFFIX=${5:?suffix}; MODE=${6:?dry|release}; shift 6
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ); FINISHED=$STARTED; BPV=unknown
while [ $# -gt 0 ]; do case "$1" in
  --started) STARTED=$2; shift 2 ;; --finished) FINISHED=$2; shift 2 ;;
  --builder-podman-version) BPV=$2; shift 2 ;; *) echo "unknown arg $1" >&2; exit 64 ;; esac; done
[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ && "$COMMIT" =~ ^[0-9a-f]{40}$ && "$TOOLS_REF" =~ ^[0-9a-f]{40}$ && "$SUFFIX" =~ ^[0-9a-z-]{4,24}$ ]] \
  || { echo "digest, commit and tools ref must be full hex; suffix 4 to 24 of 0-9a-z-" >&2; exit 64; }
case "$MODE" in dry|release) ;; *) echo "mode must be dry or release" >&2; exit 64 ;; esac
NS=pp-release; NAME="pp-e2e-${SUFFIX:0:20}-$MODE-$(date -u +%H%M%S)"; NAME=${NAME//[^a-z0-9-]/-}
kubectl -n $NS get secret pp-release-cosign pp-release-registry >/dev/null
kubectl -n $NS apply -f - <<YAML
apiVersion: batch/v1
kind: Job
metadata:
  name: $NAME
  namespace: $NS
  labels: { app.kubernetes.io/name: pp-release, app.kubernetes.io/part-of: passkey-point }
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 1200
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      labels: { app.kubernetes.io/name: pp-release, app.kubernetes.io/part-of: passkey-point }
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile: { type: RuntimeDefault }
      containers:
        - name: release
          # node:24.24.0-bookworm (git, curl, node 24 for the .ts scripts), index digest 2026-12-21
          image: docker.io/library/node@sha256:94e2ee3f505eff24c7ce2b866a6df9285f9652c42c9beefd1070ec3effc13e1f
          command: ["bash", "/scripts/e2e-sign.sh"]
          env:
            - { name: DIGEST, value: "$DIGEST" }
            - { name: SUFFIX, value: "$SUFFIX" }
            - { name: SRC_TAG, value: "$SUFFIX-unverified" }
            - { name: COMMIT, value: "$COMMIT" }
            - { name: BASE, value: "$BASE" }
            - { name: TOOLS_REF, value: "$TOOLS_REF" }
            - { name: MODE, value: "$MODE" }
            - { name: STARTED, value: "$STARTED" }
            - { name: FINISHED, value: "$FINISHED" }
            - { name: PP_BUILDER_PODMAN_VERSION, value: "$BPV" }
          resources:
            requests: { cpu: 100m, memory: 256Mi, ephemeral-storage: 256Mi }
            limits: { cpu: "1", memory: 1Gi, ephemeral-storage: 1Gi }
          securityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: ["ALL"] } }
          volumeMounts:
            - { name: script, mountPath: /scripts, readOnly: true }
            - { name: cosign, mountPath: /cosign, readOnly: true }
            - { name: registry, mountPath: /registry, readOnly: true }
            - { name: tmp, mountPath: /tmp }
      volumes:
        - name: script
          configMap: { name: pp-release-script }
        - name: cosign
          secret: { secretName: pp-release-cosign, defaultMode: 0440 }
        - name: registry
          secret:
            secretName: pp-release-registry
            defaultMode: 0440
            items: [{ key: .dockerconfigjson, path: config.json }]
        - name: tmp
          emptyDir: { sizeLimit: 768Mi }
YAML
kubectl -n $NS wait --for=condition=Ready pod -l job-name=$NAME --timeout=120s >/dev/null 2>&1 || true
kubectl -n $NS wait --for=jsonpath='{.status.conditions[?(@.type=="Complete")].status}'=True job/$NAME --timeout=1200s 2>/dev/null &
W=$!
kubectl -n $NS logs -f "job/$NAME" 2>&1 || true
wait $W && rc=0 || rc=1
kubectl -n $NS get job "$NAME" -o jsonpath='{.status.succeeded}{" succeeded, "}{.status.failed}{" failed\n"}'
exit $rc
