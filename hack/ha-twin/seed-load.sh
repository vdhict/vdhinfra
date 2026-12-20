#!/usr/bin/env bash
# Load a sanitised seed tar (from seed-export.sh) into the twin's /config PVC.
# The twin is scaled to 0 first, so HA cannot rewrite .storage on shutdown, and
# the PVC is written by a throw-away pod of the SAME image (restricted PSA, no SA
# token, default-deny). Twin-owned auth (.storage/auth*, onboarding) is never in
# the seed and is left alone. Run on the Mini with kubectl from mise.
# Usage: seed-load.sh SEED.tar
set -euo pipefail
SEED=${1:?seed tar}
NS=ha-twin
IMG=$(kubectl -n "$NS" get deploy ha-twin -o jsonpath='{.spec.template.spec.containers[0].image}')
flux suspend hr -n "$NS" ha-twin >/dev/null
trap 'flux resume hr -n "$NS" ha-twin >/dev/null || true; kubectl -n "$NS" delete pod ha-twin-seed-loader --ignore-not-found >/dev/null' EXIT
kubectl -n "$NS" scale deploy/ha-twin --replicas=0 >/dev/null
kubectl -n "$NS" wait --for=delete pod -l app.kubernetes.io/name=ha-twin --timeout=120s >/dev/null 2>&1 || true
kubectl -n "$NS" delete pod ha-twin-seed-loader --ignore-not-found >/dev/null
kubectl -n "$NS" apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Pod
metadata: {name: ha-twin-seed-loader}
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  securityContext: {runAsNonRoot: true, runAsUser: 568, runAsGroup: 568, fsGroup: 568, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: loader
      image: $IMG
      command: ["sleep", "600"]
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: ["ALL"]}}
      volumeMounts: [{name: config, mountPath: /config}]
  volumes: [{name: config, persistentVolumeClaim: {claimName: ha-twin-config}}]
YAML
kubectl -n "$NS" wait --for=condition=Ready pod/ha-twin-seed-loader --timeout=180s >/dev/null
kubectl -n "$NS" exec -i ha-twin-seed-loader -- tar xf - -C /config < "$SEED"
echo "seed loaded: $(kubectl -n "$NS" exec ha-twin-seed-loader -- sh -c 'ls /config/.storage | wc -l') storage files"
kubectl -n "$NS" scale deploy/ha-twin --replicas=1 >/dev/null
python3 -c 'import json,os,sys,time;os.makedirs(os.path.expanduser("~/.ha-twin"),exist_ok=True);json.dump({"time":os.path.getmtime(sys.argv[1]),"loaded":time.time()},open(os.path.expanduser("~/.ha-twin/seed.json"),"w"))' "$SEED"   # seed age for the gate (Argus V5)
echo "twin scaled to 1; wait for /api/config RUNNING (hack/ha-twin/twin-check.sh); a new seed has a new entity baseline: rm ~/.ha-twin/baseline.json first"
