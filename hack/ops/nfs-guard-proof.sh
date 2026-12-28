#!/usr/bin/env bash
# nfs-guard (tsk-2026-12-21-137): positive and negative proof with server-side dry runs. Nothing is created
# or changed: every request passes admission and is then thrown away. In audit mode each refused case adds one
# hit to the API server counter, so do not run it inside a counting window (see nfs-guard-count.py).
#
#   nfs-guard-proof.sh audit   # the rule warns, nothing is refused
#   nfs-guard-proof.sh deny    # the rule refuses the bad cases, everything that runs today still passes
#
# Needs kubectl with create and patch rights. Exit 0 = every case as expected.
set -uo pipefail
mode=${1:-}
[[ $mode == audit || $mode == deny ]] || { echo "usage: $0 audit|deny" >&2; exit 64; }
bad=0

nfs_server=$(kubectl get pv immich-library-nfs -o 'jsonpath={.spec.nfs.server}') || exit 2
[[ -n $nfs_server ]] || { echo "no NFS server found" >&2; exit 2; }

pod() { # <namespace> <volume yaml>
  cat <<YAML
apiVersion: v1
kind: Pod
metadata: {name: admission-proof, namespace: $1}
spec:
  containers: [{name: c, image: registry.k8s.io/pause:3.10}]
  volumes: [$2]
YAML
}

# refused <label>: the manifest on stdin must be warned about (audit) or refused (deny) by nfs-guard
refused() {
  local out rc
  out=$(kubectl create --dry-run=server -f - 2>&1); rc=$?
  if grep -q 'nfs-guard' <<<"$out" && { [[ $mode == deny && $rc != 0 ]] || [[ $mode == audit && $rc == 0 ]]; }; then
    echo "OK   negative: $1"
  else
    echo "FAIL negative: $1 (rc $rc): $(head -c 300 <<<"$out")"; bad=1
  fi
}

# passes <label> <kubectl args...>: accepted, without a word from nfs-guard
passes() {
  local label=$1 out rc; shift
  out=$(kubectl "$@" --dry-run=server 2>&1); rc=$?
  if [[ $rc == 0 ]] && ! grep -q 'nfs-guard' <<<"$out"; then
    echo "OK   positive: $label"
  else
    echo "FAIL positive: $label (rc $rc): $(head -c 300 <<<"$out")"; bad=1
  fi
}

pod default "{name: v, nfs: {server: $nfs_server, path: /volume1/family-photos}}" | refused "inline NFS volume, not listed"
pod default "{name: v, csi: {driver: nfs.csi.k8s.io}}" | refused "inline NFS CSI volume"
refused "NFS PersistentVolume, not listed" <<YAML
apiVersion: v1
kind: PersistentVolume
metadata: {name: admission-proof}
spec:
  capacity: {storage: 1Gi}
  accessModes: [ReadOnlyMany]
  nfs: {server: $nfs_server, path: /volume1/family-photos}
YAML
refused "NFS StorageClass" <<YAML
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata: {name: admission-proof}
provisioner: nfs.csi.k8s.io
YAML

f=$(mktemp); trap 'rm -f "$f"' EXIT
pod default "{name: v, emptyDir: {}}" >"$f"; passes "pod without NFS" create -f "$f"
pod media "{name: v, nfs: {server: $nfs_server, path: /volume1/MULTIMEDIA}}" >"$f"; passes "listed inline NFS volume" create -f "$f"
# every object that uses NFS today must survive an update: this is what a deploy does
# (deployments on app-template 5.x carry the suffix -web)
for w in media/plex media/radarr-web media/calibre-web media/qbittorrent-web home-automation/music-assistant home-automation/scrypted-web; do
  passes "update of deployment $w" label deployment -n "${w%/*}" "${w#*/}" admission-proof=1
done
for p in immich-library-nfs minio-nfs; do passes "update of PV $p" label pv "$p" admission-proof=1; done

exit $bad
