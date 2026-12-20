#!/usr/bin/env bash
# Fetch the newest sanitised seed (written by the ha-twin-export CronJob) from MinIO
# with the READ-ONLY seed key, to a local tar for seed-load.sh. Runs a throw-away pod
# in ha-twin (own CNP: DNS for the MinIO name + MinIO 9000 only), same mc image as the export.
# Run on the Mini with kubectl from mise. Prints counts only.
# Usage: seed-fetch.sh [OUT.tar] [OBJECT]     default OBJECT=latest.tar
set -euo pipefail
OUT=${1:-$HOME/ha-twin-seed/fetched-$(date -u +%Y%m%dT%H%M%SZ).tar}
OBJ=${2:-latest.tar}
NS=ha-twin; POD=ha-twin-seed-fetch
IMG='quay.io/minio/mc:RELEASE.2024-09-09T07-53-10Z@sha256:782e3b2caa88fb565d5c78b15575939ea9778754a4577794922c1d359c06f422'
umask 077; mkdir -p "$(dirname "$OUT")"
trap 'kubectl -n "$NS" delete pod "$POD" --ignore-not-found >/dev/null 2>&1 || true' EXIT
kubectl -n "$NS" delete pod "$POD" --ignore-not-found >/dev/null
kubectl -n "$NS" apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: $POD
  labels: {app.kubernetes.io/name: ha-twin-seed-fetch}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  dnsConfig: {options: [{name: ndots, value: "1"}]}
  securityContext: {runAsNonRoot: true, runAsUser: 568, runAsGroup: 568, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: fetch
      image: $IMG
      command: ["sleep", "300"]
      env:
        - {name: HOME, value: /tmp}
        - {name: MC_CONFIG_DIR, value: /tmp/mc}
        - {name: R_AK, valueFrom: {secretKeyRef: {name: ha-twin-seed-reader, key: R_ACCESS_KEY}}}
        - {name: R_SK, valueFrom: {secretKeyRef: {name: ha-twin-seed-reader, key: R_SECRET_KEY}}}
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}
      volumeMounts: [{name: tmp, mountPath: /tmp}]
  volumes: [{name: tmp, emptyDir: {sizeLimit: 64Mi}}]
YAML
kubectl -n "$NS" wait --for=condition=Ready pod/$POD --timeout=120s >/dev/null
kubectl -n "$NS" exec $POD -- bash -c 'mc alias set s http://minio.storage.svc.cluster.local:9000 "$R_AK" "$R_SK" >/dev/null && mc ls s/ha-twin-seed/ | wc -l | sed "s/^/objects in bucket: /" >&2 && mc cat s/ha-twin-seed/'"$OBJ" > "$OUT"
tar tf "$OUT" >/dev/null
echo "fetched $OBJ: $(wc -c < "$OUT" | tr -d ' ') bytes -> $OUT"
