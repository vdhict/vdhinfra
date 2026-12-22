# dr-proef: proof of the real restore script (tsk-2026-12-16-104)

A Job runs `hack/disaster-recovery/30-restore-volsync-app.sh` as it is on main, against a made-up app with made-up
data in its own namespace. Only the app table in `lib.sh` is replaced, by one row.

| Proven when green | How |
| --- | --- |
| Flux leaves the backup pause alone | the Job breaks a value Flux owns and waits until Flux restores it, then reads `spec.paused` |
| Restore through a VolumeSnapshot into a new volume | new claim uid, `dataSource` is a VolumeSnapshot |
| The data is the backup, not the live volume | 20 checksums, and the last heartbeat is not newer than the chosen moment |
| Flux leaves the marker and the new volume alone | same broken-value trick after the restore |
| The script refuses a second restore of another moment | exit code not 0, claim uid unchanged |

**Not proven: `flux suspend` and `flux resume`.** `proof/flux-gate.sh` only writes those two calls down. The right to
patch a Flux Kustomization cannot be limited to `spec.suspend`: with it a Job can point the Kustomization at anything,
and kustomize-controller applies that as cluster admin. Also not proven: HelmRelease owned claims, StatefulSets, the
real MinIO (restore-proef covers that), a fresh bootstrap.

A push to main during the few minutes of the restore can make Flux recreate the claim or the pod, because nothing is
suspended. The proof then fails; it cannot pass wrongly because of it.

- Result: container `proof` in the pod of Job `dr-proef-1`, termination message `DR-PROOF PASS ...` or `DR-PROOF FAIL phase=...`.
- Duration: about 15 to 45 minutes, most of it waiting for Flux (10 minutes) and the backup schedule.
- Again: remove this directory, let Flux prune it, put it back.
- Rollback, also after a green run: delete this directory. Flux removes namespace, volume, snapshots and repository.
- The two VolSync alerts skip this namespace, so removing the proof leaves no stale alert. A red run does show as a failed Job
  in the normal Kubernetes alert.
- Offline test: `python3 hack/ci/test_dr_proef.py`.
