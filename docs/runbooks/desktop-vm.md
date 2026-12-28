# Desktop VM (KubeVirt)

One Windows VM, namespace `desktop-vm`, RDP on 172.16.2.252 from LAN and WireGuard.

**No work material and no client material on this VM**, from no client at all (Argus 2026-12-27: team agents hold
cluster admin and can read it).

## Before the merge
- Argus verdict on the current head of the pull request.
- Merge vdhinfra PR 698 before this change. Its `hack/minio-iam/keys-desktop-vm.sh` supplies the MinIO user
  for `volsync/desktop-vm/*` and the Secret `minio-iam-keys-volsync-desktop`. Only the `desktop-vm` namespace
  can use `minio-keys-desktop` to read `VS_DESKTOP_VM_ACCESS_KEY` and `VS_DESKTOP_VM_SECRET_KEY`.
  Test a restore before putting personal data on the VM.
- Only after the upgrade nights of 29 and 30 December 2026: the merge installs KubeVirt on the live cluster.
- After the merge: KubeVirt `Available`, Home Assistant healthy, and the running image IDs carry the pinned
  digests (`kubectl -n kubevirt get pods -o jsonpath='{range .items[*].status.containerStatuses[*]}{.imageID}{"\n"}{end}'`)
  before the VM is started.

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

## Where it runs
Never on the node Home Assistant runs on (required anti-affinity), preferably `vdhclu01node01`. Home Assistant
has the higher priority: if it can only fit on the VM's node, the scheduler shuts the VM down (at most 180 s).
With `runStrategy: Manual` the VM then stays off until it is started by hand. The rule is checked at scheduling
time only, which is enough: in both directions the second pod is the one being scheduled.

This is also why Home Assistant wins CPU without changing it: the two never share a node. Its own request is only
10m against 93m in use (one reading, 2026-12-27); raising it helps against other pods and is a separate change.

## Backup and restore
The backup stays in the house: `minio-offsite-mirror` excludes `volsync/desktop-vm`.
VolSync, daily 04:35 UTC, 7 daily and 4 weekly, crash consistent. Restore: stop the VM, suspend the Flux
Kustomizations `desktop-vm` and `desktop-vm-backup`, and follow `components/volsync-restore` with `APP=desktop-vm`,
`VOLSYNC_CLAIM=desktop-disk`, `VOLSYNC_CAPACITY=140Gi` (the backup sets 10Gi, its cache size; a restore without
this override is too small), uid and gid 107. The quota has no room for a second 140Gi disk next to the old one.

## Complete removal
`git revert` of the merge only takes the Flux objects away: KubeVirt and the VM keep running (`prune: false`).
Revert first, otherwise Flux puts back what you delete. Then, in this order:

1. Check the revert is applied: `flux get ks -A | grep -E 'desktop-vm|kubevirt'` shows nothing.
2. `kubectl -n desktop-vm delete vm desktop` and wait until `kubectl get vmi -A` is empty.
3. `kubectl -n kubevirt delete kubevirt kubevirt --wait=true`. The operator now removes what it created
   (deployments, virt-handler, webhooks, APIServices, CRDs, cluster roles). Do not remove the operator first.
4. From a checkout of the merge commit:
   `kubectl delete --ignore-not-found -k kubernetes/main/apps/kubevirt/kubevirt/operator`
   (operator, namespace `kubevirt`, CRD `kubevirts.kubevirt.io`, ClusterRoles `kubevirt-operator` and
   `kubevirt.io:operator`, its ClusterRoleBinding, PriorityClass `kubevirt-cluster-critical`).
5. `kubectl delete priorityclass desktop-vm` and `kubectl delete namespace desktop-vm` (destroys the disk, ISO
   and TPM state volumes).
6. Read back; every line must be empty:
   `kubectl get crd,apiservice,clusterrole,clusterrolebinding,validatingwebhookconfiguration,mutatingwebhookconfiguration,validatingadmissionpolicy,validatingadmissionpolicybinding,priorityclass -o name | grep -Ei 'kubevirt|virt-|desktop-vm'`
   Delete by name what is left. A leftover webhook or APIService can block pod evictions or API discovery.
7. Nodes keep `kubevirt.io` labels and annotations: harmless; remove with `kubectl label` if wanted.
8. Remove the Secret `minio-iam-keys-volsync-desktop` from Git and its reference from the MinIO
   kustomization. Retire the MinIO user and policy. Delete the data under `volsync/desktop-vm` only
   when nobody needs it any more.

## KubeVirt upgrade
By hand, in one pull request: replace `kubevirt-operator.yaml` with the release asset, update its sha256 and
the `release:` line, every digest in the operator kustomization (`crane digest quay.io/kubevirt/<name>:<tag>`;
check on quay.io that the tag dates from the release), the virtio-container-disk in `vm.yaml`, and compare the
`*_IMAGE` names and Beta feature gates with the new source. Then run `python3 hack/ci/test_desktop_vm.py`
(not yet a CI step). KubeVirt publishes no cosign signatures or digest
list (checked 2026-12-27 for v1.10.0), so the digest is trusted on first use.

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
models. That is why the rule above holds.
