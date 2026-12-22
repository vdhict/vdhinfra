#!/usr/bin/env bash
# Prove that the pinned mc image can run our IAM scripts against the MinIO server we run (tsk-2026-12-19-132).
# Throwaway namespace, throwaway server (emptyDir), generated credentials; production MinIO is not touched.
# Run on the Mini from the repo root with kubectl from mise. Exit 0 only if every step passed.
set -euo pipefail
NS=mc-image-test
DIR=$(cd "$(dirname "$0")/.." && pwd)
MC=$(sed -n 's/^MC = "\(.*\)"$/\1/p' "$DIR/sets/gen.py")
SERVER=$(grep -m1 -o 'quay.io/minio/minio:RELEASE[^ ]*' "$DIR/../../kubernetes/main/apps/storage/minio/app/image-hold.yaml")
[ -n "$MC" ] && [ -n "$SERVER" ]
rnd() { openssl rand -hex 16; }
trap 'kubectl delete ns "$NS" --wait=false >/dev/null 2>&1 || true' EXIT
kubectl create ns "$NS" >/dev/null
kubectl label ns "$NS" pod-security.kubernetes.io/enforce=restricted >/dev/null
kubectl -n "$NS" create configmap scripts --from-file="$DIR/iam-apply.sh" --from-file="$DIR/iam-verify.sh" \
  --from-file="$DIR/policies/forge-backups-rw.json" --from-file="$DIR/policies/forge-volsync-rw.json" >/dev/null
printf 'MINIO_ROOT_USER=testroot\nMINIO_ROOT_PASSWORD=%s\nFORGE_PG_ACCESS_KEY=forge-pg\nFORGE_PG_SECRET_KEY=%s\nFORGE_VOLSYNC_ACCESS_KEY=forge-volsync\nFORGE_VOLSYNC_SECRET_KEY=%s\n' \
  "$(rnd)" "$(rnd)" "$(rnd)" | kubectl -n "$NS" create secret generic creds --from-env-file=/dev/stdin >/dev/null

CSC='securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}'
ROOTENV='env: [{name: HOME, value: /tmp}, {name: TMPDIR, value: /tmp}, {name: MINIO_ENDPOINT, value: "http://127.0.0.1:9000"}, {name: POLICY_DIR, value: /iam}, {name: MC_CONFIG_DIR, value: /tmp/mc-apply}]
      envFrom: [{secretRef: {name: creds}}]'
rootstep() { # name, bash command
  cat <<Y
    - name: $1
      image: $MC
      command: ["/bin/bash", "-c", '$2']
      $ROOTENV
      volumeMounts: [{name: iam, mountPath: /iam, readOnly: true}, {name: tmp-root, mountPath: /tmp}]
      $CSC
Y
}
verify() { # name, key prefix, own bucket, other bucket
  cat <<Y
    - name: $1
      image: $MC
      command: ["/bin/bash", "/iam/iam-verify.sh", "$3", "cnpg-backups", "volsync", "$4"]
      env:
        - {name: HOME, value: /tmp}
        - {name: TMPDIR, value: /tmp}
        - {name: MINIO_ENDPOINT, value: "http://127.0.0.1:9000"}
        - {name: MC_CONFIG_DIR, value: /tmp/mc-$1}
        - {name: S3_ACCESS_KEY, valueFrom: {secretKeyRef: {name: creds, key: $2_ACCESS_KEY}}}
        - {name: S3_SECRET_KEY, valueFrom: {secretKeyRef: {name: creds, key: $2_SECRET_KEY}}}
      volumeMounts: [{name: iam, mountPath: /iam, readOnly: true}, {name: tmp, mountPath: /tmp}]
      $CSC
Y
}
{
cat <<Y
apiVersion: v1
kind: Pod
metadata: {name: mc-test}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  activeDeadlineSeconds: 600
  securityContext: {runAsNonRoot: true, runAsUser: 65534, runAsGroup: 65534, fsGroup: 65534, seccompProfile: {type: RuntimeDefault}}
  volumes:
    - {name: iam, configMap: {name: scripts, defaultMode: 0555}}
    - {name: data, emptyDir: {sizeLimit: 1Gi}}
    - {name: tmp, emptyDir: {sizeLimit: 1Gi}}
    - {name: tmp-root, emptyDir: {medium: Memory, sizeLimit: 16Mi}}
    - {name: tmp-server, emptyDir: {sizeLimit: 64Mi}}
  initContainers:
    - name: server
      image: $SERVER
      restartPolicy: Always
      args: ["server", "/data"]
      env: [{name: HOME, value: /tmp}]
      envFrom: [{secretRef: {name: creds}}]
      volumeMounts: [{name: data, mountPath: /data}, {name: tmp-server, mountPath: /tmp}]
      startupProbe: {httpGet: {path: /minio/health/ready, port: 9000}, periodSeconds: 3, failureThreshold: 40}
      $CSC
Y
# tools the scripts and the DR one-liners call
rootstep tools 'for t in bash sh mc cut date dd sha256sum mktemp rm mkdir wc sleep tail sort tr awk; do command -v $t >/dev/null && echo "tool $t ok" || echo "tool $t MISSING"; done; mc --version | head -n1'
rootstep foreign 'mc alias set r "$MINIO_ENDPOINT" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc mb --ignore-existing r/cnpg-backups r/volsync; rm -rf "$MC_CONFIG_DIR"'
rootstep apply '/iam/iam-apply.sh apply'
rootstep apply-again '/iam/iam-apply.sh apply'
verify verify-pg FORGE_PG forge-backups forge-volsync
verify verify-volsync FORGE_VOLSYNC forge-volsync forge-backups
rootstep remove '/iam/iam-apply.sh remove'
cat <<Y
  containers:
    - name: done
      image: $MC
      command: ["/bin/bash", "-c", "echo ALL-STEPS-PASSED"]
      $CSC
Y
} | kubectl -n "$NS" apply -f - >/dev/null

p=""
for _ in $(seq 1 100); do
  p=$(kubectl -n "$NS" get pod mc-test -o jsonpath='{.status.phase}')
  case $p in Succeeded|Failed) break;; esac; sleep 6
done
for c in tools foreign apply apply-again verify-pg verify-volsync remove done; do
  echo "== $c"
  kubectl -n "$NS" logs mc-test -c "$c" 2>/dev/null | grep -E '^(tool |mc |FATAL|FAIL|VERDICT|APPLY|REMOVE|ALL-STEPS|mc: <ERROR>)|POSTCHECK' || echo "(no summary lines)"
done
echo "pod phase: $p"
[ "$p" = Succeeded ]
