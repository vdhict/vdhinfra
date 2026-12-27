# Desktop VM (KubeVirt)

One Windows VM, namespace `desktop-vm`, RDP on 172.16.2.252 from LAN and WireGuard.

## Before the merge
- Argus verdict on the pull request.
- MinIO user and policy for `volsync/desktop-vm/*` plus the keys `VS_DESKTOP_VM_ACCESS_KEY` and
  `VS_DESKTOP_VM_SECRET_KEY` in the volsync-apps key set (see `hack/minio-iam/`). Without them only the backup
  Kustomization stays not ready; no personal data goes on the VM before a restore was tried.
- Not in the nights of the Cilium and Kubernetes upgrades.

## Install and first test
1. Fetch the evaluation ISO: `hack/ops/desktop-vm/iso-fetch-job.yaml`.
2. `virtctl -n desktop-vm start desktop`, then `virtctl -n desktop-vm vnc desktop`; press a key to boot the CD.
3. In setup load the storage driver from the drivers CD (`viostor`), afterwards the network driver (`NetKVM`)
   and the guest tools.
4. Enable Remote Desktop with Network Level Authentication, a strong local password, BitLocker on the system
   disk; keep the recovery key outside the VM.
5. Test RDP from LAN and from WireGuard; test that a device outside both ranges is refused.
6. Remove the `install` and `drivers` disks and their volumes and set `runStrategy: Always` in `vm.yaml`.

Stop: `virtctl -n desktop-vm stop desktop`. Once `runStrategy` is `Always`, commit `Halted` for maintenance; Flux
reverts a manual change.

## Backup and restore
VolSync, daily 04:35 UTC, 7 daily and 4 weekly, crash consistent. Restore: stop the VM, suspend the Flux
Kustomizations `desktop-vm` and `desktop-vm-backup`, and follow `components/volsync-restore` with `APP=desktop-vm`,
`VOLSYNC_CLAIM=desktop-disk`, `VOLSYNC_CAPACITY=140Gi` (the backup sets 10Gi, its cache size; a restore without
this override is too small), uid and gid 107. The quota has no room for a second 140Gi disk next to the old one.

## Rollback
`git revert` of the merge only takes the Flux objects away: KubeVirt and the VM keep running (`prune: false`).
Remove by hand in this order: VM, the KubeVirt custom resource (wait until gone), operator, PVCs, namespaces.

## Node failure
CPU requests on the three workers total about 16.4 cores (measured 2026-12-27) and two workers allocate 15.9, so
after losing a worker the VM may stay Pending; that is intended (lowest priority). A dead node also needs the
taint `node.kubernetes.io/out-of-service` before the RWO disk can move. Start it by hand while `runStrategy` is
Manual.

## Kubernetes upgrades
Check the KubeVirt support matrix before a minor upgrade; v1.10.0 is built against Kubernetes 1.36 libraries.

## Licence
The evaluation is time limited. Remote-only use of Windows 11 needs a VDA per user subscription (or a licence that
includes it); retail and OEM Pro terms do not cover it.

## Who can see into the VM
Anyone with cluster admin rights can open the console or read the disk, including team agents that run on cloud
models. Before client data goes on this VM that access must be closed off and checked.
