#!/usr/bin/env bash
# Runs the real defrag script in a throwaway pod with a stub talosctl (no Talos access, no etcd touched); gzip and
# sops are real. Scenarios: order and encryption, nothing to do, unhealthy after a defrag, failed snapshot.
set -euo pipefail
NS=etcd-defrag-test
D=$(cd "$(dirname "$0")/../.." && pwd)/kubernetes/main/apps/etcd-maintenance/defrag/app
T=$(mktemp -d); trap 'rm -rf "${T:?}"; kubectl delete ns "$NS" --wait=false >/dev/null 2>&1 || true' EXIT
TOOLS=$(sed -n 's/^ *image: \(docker.io.*\)$/\1/p' "$D/cronjob.yaml")
SOPS=$(sed -n 's/.*reference: "\(ghcr.io\/getsops[^"]*\)".*/\1/p' "$D/cronjob.yaml")
R=$(sed -n 's/.*name: AGE_RECIPIENT, value: "\([^"]*\)".*/\1/p' "$D/cronjob.yaml")
cp "$D/defrag.sh" "$T/defrag.sh"
cat > "$T/stub" <<'X'
#!/usr/bin/env bash
# members .84 (leader), .85, .86; state in $S
shift 2
case "$1 $2" in
  "etcd status")
    echo "NODE MEMBER DB SIZE IN USE LEADER RAFT INDEX RAFT TERM RAFT APPLIED INDEX LEARNER PROTOCOL STORAGE ERRORS"
    for n in 84 85 86; do
      p=40.00; [ "$SCEN" = full ] && p=99.00; grep -q "defrag $n" $S 2>/dev/null && p=100.00
      err=""; [ "$SCEN" = sick ] && [ -s $S ] && [ $n = 85 ] && err=" broken"
      echo "172.16.2.$n id$n 240 MB 98 MB ($p%) id84 1 25 1 false 3.7.4 3.7.0$err"
    done ;;
  "etcd alarm") : ;;
  "etcd snapshot") [ "$SCEN" = nosnap ] && exit 1; head -c 3000000 /dev/urandom > "$3"; echo 'snapshot info: hash 1, revision 2, total keys 9000, total size 3000000' ;;
esac
X
cat > "$T/stubdefrag" <<'X'
#!/usr/bin/env bash
if [ "$3 $4" = "etcd defrag" ]; then echo "defrag ${2##*.}" >> $S; exit 0; fi
exec bash /t/stub "$@"
X
cat > "$T/run.sh" <<'X'
export PATH=$PATH:/sops/usr/local/bin NODES="172.16.2.84 172.16.2.85 172.16.2.86" WAIT=0 TALOSCTL=/tmp/tc
cp /t/stubdefrag /tmp/tc; chmod +x /tmp/tc
fail=0
for SCEN in ok full sick nosnap; do
  export SCEN S=/tmp/$SCEN.state WORK=/tmp/$SCEN.work BACKUP=/tmp/$SCEN.backup; mkdir -p $WORK $BACKUP; : > $S
  rc=0; bash /t/defrag.sh > /tmp/$SCEN.log 2>&1 || rc=$?
  order=$(awk '{printf "%s ", $2}' $S); enc=$(ls $BACKUP | grep -c 'sops$'); plain=$(ls -A $WORK | wc -l | tr -d ' ')
  echo "$SCEN rc=$rc order=[$order] encrypted=$enc plaintext_left=$plain"
  case "$SCEN:$rc:$order:$enc:$plain" in
    "ok:0:85 86 84 :1:0"|"full:0::0:0"|"sick:1:85 :1:0"|"nosnap:1::0:0") ;;
    *) fail=1; sed -n '1,12p' /tmp/$SCEN.log ;;
  esac
done
[ $fail = 0 ] && echo ALL-SCENARIOS-PASSED; exit $fail
X
kubectl create ns "$NS" >/dev/null; kubectl label ns "$NS" pod-security.kubernetes.io/enforce=restricted >/dev/null
kubectl -n "$NS" create configmap t --from-file="$T" >/dev/null
kubectl -n "$NS" apply -f - >/dev/null <<Y
apiVersion: v1
kind: Pod
metadata: {name: t}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  activeDeadlineSeconds: 300
  securityContext: {runAsNonRoot: true, runAsUser: 65534, seccompProfile: {type: RuntimeDefault}}
  volumes:
    - {name: t, configMap: {name: t}}
    - {name: tmp, emptyDir: {sizeLimit: 256Mi}}
    - {name: sops, image: {reference: "$SOPS", pullPolicy: IfNotPresent}}
  containers:
    - name: t
      image: $TOOLS
      command: ["/bin/bash", "/t/run.sh"]
      env: [{name: HOME, value: /tmp}, {name: AGE_RECIPIENT, value: "$R"}]
      volumeMounts: [{name: t, mountPath: /t}, {name: tmp, mountPath: /tmp}, {name: sops, mountPath: /sops}]
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}
Y
p=""; for _ in $(seq 1 50); do p=$(kubectl -n "$NS" get pod t -o jsonpath='{.status.phase}'); case $p in Succeeded|Failed) break;; esac; sleep 4; done
kubectl -n "$NS" logs t; [ "$p" = Succeeded ]
