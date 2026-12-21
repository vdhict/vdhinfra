#!/usr/bin/env bash
# Run the Passkey Point release Job on the cluster (namespace pp-release). See docs/runbooks/passkey-point-release-cluster.md.
#   hack/ops/pp-release-cluster.sh <full-sha> <suffix> <dry|release> [--source-suffix -unverified|""] [--started ISO --finished ISO] [--builder-podman-version V]
# dry (default source "": the existing release tags) re-checks an existing release without writing a signature or a tag.
# release (source -unverified) signs, attests, verifies and tags a fresh build. Logs go to stdout; the Job is removed after.
set -euo pipefail
COMMIT=${1:?commit}; SUFFIX=${2:?suffix}; MODE=${3:?dry|release}; shift 3
SRC=""; [ "$MODE" = release ] && SRC="-unverified"
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ); FINISHED=$STARTED; BPV=unknown
while [ $# -gt 0 ]; do case "$1" in
  --source-suffix) SRC=$2; shift 2 ;; --started) STARTED=$2; shift 2 ;; --finished) FINISHED=$2; shift 2 ;;
  --builder-podman-version) BPV=$2; shift 2 ;; *) echo "unknown arg $1" >&2; exit 64 ;; esac; done
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ && "$SUFFIX" =~ ^[0-9a-z]{4,16}$ ]] || { echo "commit must be the full 40-character sha; suffix 4 to 16 of 0-9a-z" >&2; exit 64; }
NS=pp-release; NAME="pp-release-$SUFFIX-$MODE-$(date -u +%H%M%S)"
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
          command: ["bash", "/scripts/release.sh"]
          env:
            - { name: COMMIT, value: "$COMMIT" }
            - { name: SUFFIX, value: "$SUFFIX" }
            - { name: MODE, value: "$MODE" }
            - { name: SOURCE_TAG_SUFFIX, value: "$SRC" }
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
