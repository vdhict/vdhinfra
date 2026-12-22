#!/usr/bin/env bash
# Print the ID of the newest postgres16 barman base backup on MinIO (stdout, one line).
# A short-lived Pod in `storage` reads the bucket with the MinIO root Secret (`minio-secret`)
# through envFrom, so no credential passes through this shell. DR_DRY_RUN=1 prints the Pod manifest instead.
source "$(dirname "$0")/lib.sh"
require_tools kubectl

IMAGE="docker.io/pgsty/mc:RELEASE.2026-12-16T00-00-00Z@sha256:6dbd022bd3c11bad8242646240b8fcd28f6facc1121b3616f6d0a49771f05080"
# shellcheck disable=SC2016  # the variables expand inside the Pod, not here
SCRIPT='mc --config-dir /tmp/mc alias set local http://minio.storage.svc.cluster.local:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1 || exit 1
mc --config-dir /tmp/mc ls local/cnpg-backups/postgres16/postgres16/base/ | while read -r l; do echo "${l##* }"; done | tr -d / | grep -E "^[0-9]{8}T[0-9]{6}$" | sort | tail -1'

manifest=$(cat <<YAML
apiVersion: v1
kind: Pod
metadata:
  generateName: dr-list-bk-
  namespace: storage
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 65534
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: mc
      image: $IMAGE
      command: ["/bin/sh", "-c"]
      args:
        - |
$(sed 's/^/          /' <<< "$SCRIPT")
      envFrom:
        - secretRef:
            name: minio-secret
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: tmp
          mountPath: /tmp
  volumes:
    - name: tmp
      emptyDir: {}
YAML
)
if [[ ${DR_DRY_RUN:-0} == 1 ]]; then
  echo "$manifest"
  exit 0
fi
pod=$(kubectl -n storage create -f - -o name <<< "$manifest") || fatal "could not start the backup-list pod"
trap 'kubectl -n storage delete "$pod" --ignore-not-found >/dev/null 2>&1' EXIT
kubectl -n storage wait "$pod" --for=jsonpath='{.status.phase}'=Succeeded --timeout=120s >/dev/null \
  || fatal "backup-list pod did not finish. Look at: kubectl -n storage logs $pod"
id=$(kubectl -n storage logs "$pod" | tail -1)
[[ $id =~ ^[0-9]{8}T[0-9]{6}$ ]] || fatal "no base backup ID found in MinIO (got '$id')"
echo "$id"
