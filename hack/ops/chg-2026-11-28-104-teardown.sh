#!/usr/bin/env bash
# chg-2026-11-28-104 teardown of the G1 row k forge restore drill (C6).
# Literal names only; called on its own, never inline. No rm.
#  1. refuse unless ns forge-drill carries the drill label
#  2. record every PV (name, class, rbd pool/image or openebs path)
#  3. scale forgejo-drill to 0, delete Cluster forge-drill-pg and
#     ReplicationDestination forgejo-drill, wait until 0 pods remain, so the
#     CiliumNetworkPolicies outlive every pod
#  4. delete the namespace (--wait)
#  5. verify: each PV gone; each rbd image absent from `rbd ls` AND
#     `rbd trash ls`; openebs cleanup pods not Failed
#  exit 0 only when nothing remains. The VolSync controller restart is a
#  separate script (chg-2026-11-28-104-volsync-restart.sh).
set -uo pipefail
NS="forge-drill"
OUT=${1:?outfile for the PV record}
[[ "${NS:?}" == "forge-drill" ]] || { echo "refuse: unexpected ns"; exit 2; }
kubectl get ns "$NS" -o jsonpath='{.metadata.labels.vdh\.drill/chg}' | grep -qx 'chg-2026-11-28-104' \
  || { echo "refuse: ns $NS missing or lacks drill label"; exit 2; }
kubectl get pvc -n "$NS" -o jsonpath='{range .items[*]}{.spec.volumeName}{"\n"}{end}' | while read -r pv; do
  [ -n "$pv" ] || continue
  kubectl get pv "$pv" -o jsonpath='{.metadata.name} {.spec.storageClassName} {.spec.csi.volumeAttributes.pool} {.spec.csi.volumeAttributes.imageName}{.spec.local.path}{.spec.hostPath.path}{"\n"}'
done > "$OUT"
echo "recorded PVs: $(grep -c . "$OUT")"
kubectl -n "$NS" scale deployment/forgejo-drill --replicas=0 2>/dev/null || true
kubectl -n "$NS" delete clusters.postgresql.cnpg.io forge-drill-pg --ignore-not-found --wait=true --timeout=5m
kubectl -n "$NS" delete replicationdestinations.volsync.backube forgejo-drill --ignore-not-found --wait=true --timeout=5m
for i in $(seq 60); do
  n=$(kubectl -n "$NS" get pods --no-headers 2>/dev/null | grep -c .)
  [ "$n" -eq 0 ] && break; sleep 5
done
echo "pods left before ns delete: $n"
[ "$n" -eq 0 ] || { echo "STOP: pods still present, ns kept (policies stay in force)"; exit 1; }
kubectl delete namespace "$NS" --wait=true --timeout=15m
left=0
for i in $(seq 36); do
  left=0
  while read -r pv sc pool img; do
    if kubectl get pv "$pv" >/dev/null 2>&1; then left=$((left+1)); continue; fi
    if [ "$sc" = rook-ceph-block ] && [ -n "$img" ]; then
      if kubectl -n rook-ceph exec deploy/rook-ceph-tools -- rbd ls -p "$pool" | grep -qx "$img"; then left=$((left+1)); continue; fi
      if kubectl -n rook-ceph exec deploy/rook-ceph-tools -- rbd trash ls -p "$pool" | awk '{print $2}' | grep -qx "$img"; then left=$((left+1)); continue; fi
    fi
  done < "$OUT"
  [ "$left" -eq 0 ] && break; sleep 10
done
while read -r pv sc pool img; do
  pvs=$(kubectl get pv "$pv" >/dev/null 2>&1 && echo present || echo gone)
  if [ "$sc" = rook-ceph-block ]; then
    a=$(kubectl -n rook-ceph exec deploy/rook-ceph-tools -- rbd ls -p "$pool" | grep -cx "$img")
    t=$(kubectl -n rook-ceph exec deploy/rook-ceph-tools -- rbd trash ls -p "$pool" | awk '{print $2}' | grep -cx "$img")
    echo "PV $pv class=$sc pv=$pvs rbd_ls=$a rbd_trash=$t"
  else
    f=$(kubectl get pods -A --no-headers 2>/dev/null | grep "$pv" | grep -vc -E 'Completed|Succeeded')
    echo "PV $pv class=$sc pv=$pvs cleanup_pods_not_succeeded=$f"
    [ "$f" -eq 0 ] || left=$((left+1))
  fi
done < "$OUT"
kubectl get ns "$NS" >/dev/null 2>&1 && { echo "ns still present"; left=$((left+1)); } || echo "ns $NS gone"
echo "TEARDOWN $( [ "$left" -eq 0 ] && echo PASS || echo "FAIL left=$left" )"
[ "$left" -eq 0 ]
