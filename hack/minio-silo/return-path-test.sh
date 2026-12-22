#!/usr/bin/env bash
# Way back from Silo without data loss (tsk-2026-12-20-121). Old MinIO (A) and Silo (B) side by side, each on its
# OWN volume; data moves only over S3. Proves: copy A to B, work on B, copy the difference back to A, and A then holds
# exactly what B holds (objects, SSE-S3, a restic repo, an IAM user). Synthetic data, emptyDir, throwaway namespace.
# Production is not touched. Run on the Mini with kubectl from mise. Exit 0 only if every step passed.
set -euo pipefail
NS=minio-silo-return
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
MC=$(sed -n 's/^ *image: \(docker.io\/pgsty\/mc:.*\)$/\1/p' "$ROOT/kubernetes/main/apps/ha-twin/export/app/cronjob.yaml" | head -1)
OLD=$(grep -m1 -o 'quay.io/minio/minio:RELEASE[^ ]*' "$ROOT/kubernetes/main/apps/storage/minio/app/image-hold.yaml")
SILO=$(grep -m1 -o 'docker.io/pgsty/silo:RELEASE[^ ]*' "$ROOT/kubernetes/main/apps/minio-canary/fullscale/fullscale.yaml")
RESTIC=$(grep -m1 -o 'quay.io/backube/volsync:[^" ]*' "$ROOT/hack/minio-iam/job.yaml")
[ -n "$MC" ] && [ -n "$OLD" ] && [ -n "$SILO" ] && [ -n "$RESTIC" ]
kubectl create ns "$NS" >/dev/null
trap 'kubectl delete ns "$NS" --wait=false >/dev/null 2>&1 || true' EXIT
kubectl label ns "$NS" pod-security.kubernetes.io/enforce=restricted >/dev/null
printf 'MINIO_ROOT_USER=testroot\nMINIO_ROOT_PASSWORD=%s\nMINIO_KMS_SECRET_KEY=test-key:%s\nUSER_SK=%s\nRESTIC_PASSWORD=%s\n' \
  "$(openssl rand -hex 16)" "$(openssl rand -base64 32)" "$(openssl rand -hex 16)" "$(openssl rand -hex 16)" |
  kubectl -n "$NS" create secret generic creds --from-env-file=/dev/stdin >/dev/null

WORK=$(mktemp -d); trap 'rm -rf "${WORK:?}"; kubectl delete ns "$NS" --wait=false >/dev/null 2>&1 || true' EXIT
cat > "$WORK/lib.sh" <<'L'
set -euo pipefail
shopt -s inherit_errexit
export MC_NO_COLOR=1 MC_CONFIG_DIR=/tmp/mc
al() { mc alias set a http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null; mc alias set b http://127.0.0.1:9100 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null; }
gen() { dd if=/dev/urandom of="$1" bs=1048576 count="$2" status=none; }
# sha list of every object in bucket $2 of alias $1
sums() { local d; d=$(mktemp -d /work/s.XXXXXX); mc cp --quiet --recursive "$1/$2/" "$d/" >/dev/null; ( cd "$d"; shopt -s globstar nullglob dotglob; for f in **/*; do [ -f "$f" ] && sha256sum "$f"; done ); rm -rf "$d"; }
L
cat > "$WORK/seed.sh" <<'L'
. /s/lib.sh; al
mkdir -p /work/src
for i in $(seq 1 200); do gen /work/src/s$i 1; done
for i in $(seq 1 4); do gen /work/src/big$i 256; done
mc mb a/plain a/enc a/restic >/dev/null; mc encrypt set sse-s3 a/enc >/dev/null
mc cp --quiet --recursive /work/src/ a/plain/ >/dev/null
for i in $(seq 1 50); do mc cp --quiet /work/src/s$i a/enc/e$i >/dev/null; done
printf '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["s3:*"],"Resource":["arn:aws:s3:::plain","arn:aws:s3:::plain/*"]}]}' > /tmp/p.json
mc admin policy create a plain-rw /tmp/p.json >/dev/null; mc admin user add a app "$USER_SK" >/dev/null; mc admin policy attach a plain-rw --user app >/dev/null
echo "seed ok"
L
cat > "$WORK/restic1.sh" <<'L'
set -euo pipefail
export HOME=/tmp AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD"
mkdir -p /work/rd; for i in $(seq 1 40); do dd if=/dev/urandom of=/work/rd/f$i bs=1048576 count=4 status=none; done
restic -q -r s3:http://127.0.0.1:9000/restic init; restic -q -r s3:http://127.0.0.1:9000/restic backup /work/rd; echo "restic backup on A ok"
L
cat > "$WORK/forward.sh" <<'L'
. /s/lib.sh; al
mc mb b/plain b/enc b/restic >/dev/null; mc encrypt set sse-s3 b/enc >/dev/null
cd /tmp; mc admin cluster iam export a >/dev/null; mc admin cluster iam import b /tmp/a-iam-info.zip >/dev/null; rm -f /tmp/a-iam-info.zip
t0=$(date +%s); for x in plain enc restic; do mc mirror --quiet --preserve a/$x b/$x >/dev/null; done; t=$(( $(date +%s)-t0 ))
echo "forward copy seconds=$t"
for x in plain enc restic; do A=$(sums a $x); B=$(sums b $x); [ -n "$A" ] && [ "$A" = "$B" ] && echo "forward $x equal n=$(echo "$B" | wc -l)" || { echo "forward $x DIFFERENT"; exit 1; }; done
mc alias set bapp http://127.0.0.1:9100 app "$USER_SK" >/dev/null; mc ls bapp/plain >/dev/null && echo "iam user works on B"
mc ls bapp/enc >/dev/null 2>&1 && { echo "iam user NOT scoped on B"; exit 1; } || echo "iam user scoped on B"
# from here B is "production": new, changed and deleted objects
gen /tmp/n 8; for i in $(seq 1 30); do mc cp --quiet /tmp/n b/plain/new$i >/dev/null; done
gen /tmp/c 2; mc cp --quiet /tmp/c b/plain/s1 >/dev/null; gen /tmp/c 1; mc cp --quiet /tmp/c b/plain/s2 >/dev/null
for i in $(seq 1 10); do mc cp --quiet /tmp/n b/enc/enew$i >/dev/null; done
for i in $(seq 100 119); do mc rm --quiet b/plain/s$i >/dev/null; done
echo "work on B ok"
L
cat > "$WORK/restic2.sh" <<'L'
set -euo pipefail
export HOME=/tmp AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD"
dd if=/dev/urandom of=/work/rd/f1 bs=1048576 count=4 status=none; rm /work/rd/f2
R=s3:http://127.0.0.1:9100/restic
restic -q -r $R backup /work/rd; restic -q -r $R forget --keep-last 1 --prune >/dev/null; restic -q -r $R check
( cd /work/rd; sha256sum f* ) > /work/rd.sha; echo "restic backup, forget and prune on B ok"
L
cat > "$WORK/back.sh" <<'L'
. /s/lib.sh; al
t0=$(date +%s); for x in plain enc restic; do mc mirror --quiet --preserve --overwrite --remove b/$x a/$x >/dev/null; done; t=$(( $(date +%s)-t0 ))
echo "copy back seconds=$t"
rc=0
for x in plain enc restic; do A=$(sums a $x); B=$(sums b $x); if [ -n "$A" ] && [ "$A" = "$B" ]; then echo "back $x equal n=$(echo "$A" | wc -l)"; else echo "back $x DIFFERENT"; rc=1; fi; done
for k in enc/e1 enc/enew1; do case "$(mc --json stat a/$k)" in *[Ee]ncryption*AES256*|*AES256*) echo "sse on A $k ok";; *) echo "sse on A $k MISSING"; rc=1;; esac; done
exit $rc
L
cat > "$WORK/restic3.sh" <<'L'
set -euo pipefail
export HOME=/tmp AWS_ACCESS_KEY_ID="$MINIO_ROOT_USER" AWS_SECRET_ACCESS_KEY="$MINIO_ROOT_PASSWORD"
R=s3:http://127.0.0.1:9000/restic
restic -q -r $R check --read-data; restic -q -r $R restore latest --target /work/out
( cd /work/out/work/rd; sha256sum -c /work/rd.sha --quiet )
echo "restic check --read-data and restore from old MinIO ok"
restic -q -r $R backup /work/rd
echo "new restic backup on old MinIO ok"
L
kubectl -n "$NS" create configmap scripts --from-file="$WORK" >/dev/null

CSC='securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}'
step() { # name image script
  cat <<Y
    - name: $1
      image: $2
      command: ["/bin/bash", "/s/$3"]
      env: [{name: HOME, value: /tmp}]
      envFrom: [{secretRef: {name: creds}}]
      volumeMounts: [{name: s, mountPath: /s, readOnly: true}, {name: work, mountPath: /work}, {name: tmp, mountPath: /tmp}]
      resources: {requests: {cpu: 100m, memory: 256Mi}, limits: {memory: 1Gi}}
      $CSC
Y
}
server() { # name image vol port consoleport extra-argv0
  cat <<Y
    - name: $1
      image: $2
      restartPolicy: Always
      args: [$6"server", "/data", "--address", ":$4", "--console-address", ":$5"]
      env: [{name: HOME, value: /tmp}, {name: MINIO_UPDATE, value: "off"}]
      envFrom: [{secretRef: {name: creds}}]
      volumeMounts: [{name: $3, mountPath: /data}, {name: tmp-$1, mountPath: /tmp}]
      startupProbe: {httpGet: {path: /minio/health/ready, port: $4}, periodSeconds: 3, failureThreshold: 40}
      resources: {requests: {cpu: 100m, memory: 256Mi}, limits: {memory: 1Gi}}
      $CSC
Y
}
{
cat <<Y
apiVersion: v1
kind: Pod
metadata: {name: return-test}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  activeDeadlineSeconds: 1500
  securityContext: {runAsNonRoot: true, runAsUser: 65534, runAsGroup: 65534, fsGroup: 65534, seccompProfile: {type: RuntimeDefault}}
  volumes:
    - {name: s, configMap: {name: scripts}}
    - {name: data-old, emptyDir: {sizeLimit: 5Gi}}
    - {name: data-silo, emptyDir: {sizeLimit: 5Gi}}
    - {name: work, emptyDir: {sizeLimit: 8Gi}}
    - {name: tmp, emptyDir: {sizeLimit: 1Gi}}
    - {name: tmp-old, emptyDir: {sizeLimit: 64Mi}}
    - {name: tmp-silo, emptyDir: {sizeLimit: 64Mi}}
  initContainers:
Y
server old "$OLD" data-old 9000 9001 ""
server silo "$SILO" data-silo 9100 9101 '"silo", '
step seed "$MC" seed.sh
step restic-a "$RESTIC" restic1.sh
step forward "$MC" forward.sh
step restic-b "$RESTIC" restic2.sh
step back "$MC" back.sh
step restic-back "$RESTIC" restic3.sh
cat <<Y
  containers:
    - name: done
      image: $MC
      command: ["/bin/bash", "-c", "echo ALL-STEPS-PASSED"]
      $CSC
Y
} | kubectl -n "$NS" apply -f - >/dev/null

p=""
for _ in $(seq 1 260); do
  p=$(kubectl -n "$NS" get pod return-test -o jsonpath='{.status.phase}')
  case $p in Succeeded|Failed) break;; esac; sleep 6
  [ "$(curl -sk -m 10 -o /dev/null -w '%{http_code}' https://hass.bluejungle.net)" = 200 ] || { echo "HA not 200, abort"; exit 1; }
done
for c in seed restic-a forward restic-b back restic-back done; do
  echo "== $c"; kubectl -n "$NS" logs return-test -c "$c" 2>&1 | tail -n 14 | cut -c1-200
done
echo "pod phase: $p"
[ "$p" = Succeeded ]
