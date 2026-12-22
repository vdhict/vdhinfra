# Runbook: MinIO 2024-09-09 to Silo 2026-12-16, with Silo on its own volume

Card tsk-2026-12-20-121 (vault). Status: plan. Nothing executed on production. The earlier in-place swap on the same
datadir is withdrawn: old MinIO cannot read what Silo wrote, so never mount the MinIO datadir in Silo.

## What the proofs showed (measured on throwaway data in `minio-canary`, CephFS)

| proof | result |
|---|---|
| objects plain and SSE-S3 (static KMS key env) | Silo reads old data, md5 equal, KMS key status ok, new SSE object ok |
| restic (check --read-data, restore) | Silo reads old repo, sha256 equal, new backup and check ok |
| barman-cloud (backup, WAL, restore, replay) | Silo restores a MinIO-written backup, 12000 rows md5 equal |
| 60 GiB scale, then old MinIO reads the same datadir | 2026-12-22: Silo passes, old MinIO FAILS (`Unknown xl meta version 3`) |
| uid 1032 on NFS | not tested: every proof ran on CephFS as uid 26 |

## What is proven and what is not

A sequential round trip passed on 2026-12-22 01:30 (emptyDir, about 1.2 GiB): copy to Silo, work on Silo, copy back with
`--overwrite --remove`; old MinIO then holds the same objects, SSE-S3 kept, restic check and restore pass. It never ran a
writer during a copy.

Two Jobs in `kubernetes/main/apps/minio-canary` test what was missing. They run once when their `install.yaml` is in
the kustomization of that directory; the result is the termination message. Until that says PASS, nothing is proven.

| Job | gate point | proves when PASS |
|---|---|---|
| `switch-driver-1` (`switch/`) | 1, and 2 inside the cluster | both Services move to Silo and back by the pod label; while fenced no write is acknowledged on either address, long uploads are cut, no acknowledged write is lost |
| `hack/minio-silo/mini-probe.py` on the Mini | 2, from the Mini | the same for the LAN address; `run` before the merge, `judge` afterwards |
| `return-path-1` (`return-path/`) | 3 | the round trip with a writer during both copies; the content check finds a same-size overwrite |

The canary differs from production: volumes on CephFS and emptyDir, not NFS with uid 1032, small data, no CNPG or VolSync
as writer, and a Job changes the pod label where production does it with a commit.

Not proven, whatever these Jobs say: the standby copy, `mc mirror --watch` against Silo, NFS with uid 1032, 60 GB over NFS,
versioned buckets, bucket settings export, the content check at full size.

## Hard stops (check first)

- A bucket has versioning enabled or suspended with history, object lock or retention (`mc version info`,
  `mc retention info`): an object copy carries current versions only. Stop; this runbook does not cover it.
- No NAS snapshot of the `minio` share, no DSM login, or no free space for a second share.
- A CNPG volume without room to queue WAL for the whole window (`pg_wal` grows while archiving fails).

## Writers

| writer | endpoint | how it stops |
|---|---|---|
| VolSync/restic (19 ReplicationSources) | `minio` | `spec.paused: true` via git, wait for running movers |
| CNPG `database/postgres16`, `devtools/forge-pg`, `photos/immich-pg` | `minio` | cannot be paused: archiving fails and queues locally |
| `ha-twin/ha-twin-export` | `minio` | suspend, wait for active Job |
| Mac Mini backup, rclone | `minio-lb` 172.16.2.245 | stop the job on the Mini; the fence closes the path |
| `storage/minio-offsite-mirror` (reads, but `rclone sync` deletes in Azure) | `minio` | suspend BEFORE any transition, wait for active Job |

Check the list again on the day (`kubectl get replicationsource,cronjob -A`, CNPG clusters).

## Which pod the Services select (prepare once, days before)

Today both Services select the MinIO pod by name: `minio` (chart: name, instance, component) and `minio-lb` (name
`minio`). A Deployment selector is immutable and stays as it is. The Services move to one extra pod label,
`storage.vdhict.nl/s3-front: "true"`, which may be added to and removed from a pod template. In this order:

1. MinIO HelmRelease: `controllers.minio.pod.labels` gets the label. The pod restarts once (short S3 outage). Wait
   for Ready and check the label.
2. Next commit: `minio-lb` (`loadbalancer.yaml`) selects only the label; `minio` gets the same selector through a
   HelmRelease `postRenderers` kustomize patch (replace `/spec/selector`). Names and addresses do not change. Check
   both EndpointSlices show the MinIO pod.
3. Same commit: the network policies that allow egress to `app.kubernetes.io/name: minio` select the label instead
   (ha-twin reseed, export and seed-fetch, immich-pg, the volsync movers of family-ai, ntfy and vikunja; search again
   on the day). Otherwise they block Silo.

The Silo Deployment is named and labelled `silo`, never `app.kubernetes.io/name: minio`, so neither the old selector
of `minio-lb` nor the MinIO Deployment can pick it up. Each server also gets its own migration Service selecting its
name label (`minio-migrate`, `silo-migrate`).

## Fence a server (used in both directions)

Removing endpoints is not enough: open connections and accepted uploads keep running. So, in this order:

1. Stop the writers above.
2. One commit: the server's pod template loses `storage.vdhict.nl/s3-front`. No pod carries the label now, so both
   Services are empty. A CiliumNetworkPolicy that is in place days before selects the server's pods WITHOUT the label and
   allows port 9000 from the migration pod only (shape: `minio-canary/switch/app/fence.yaml`), so it closes the pod in
   the same step.
3. The pod is replaced (Recreate), which cuts open connections; an upload that was not acknowledged is retried.
4. Prove it: a request to `minio.storage.svc` and to 172.16.2.245:9000 must fail, also from the Mini; the migration
   Service answers. If either address still answers, stop.

Opening a server is the reverse in a second commit: its pod template gets the label. Never both servers in one state:
check that exactly one pod carries the label.

## Cut over to Silo

1. Prepare: new NAS shared folder (not inside `/volume1/minio`), own PV, Deployment and Services, same root
   credentials and KMS key. Buckets with the same encryption, lifecycle and policies, `mc admin cluster iam
   export` and `import`.
2. Copy while production runs (`mc mirror --preserve --overwrite`), repeat until the delta is small. No `--remove`.
3. Suspend the off-site mirror. Fence MinIO.
4. Last `mc mirror --preserve --overwrite --remove`, after listing the keys that exist only on Silo (`mc diff`): there
   should be only objects that were deleted on MinIO during the copy.
5. Content check: SHA-256 of every object on both sides (`mc cat` piped to `sha256sum`), same key lists, encryption
   flag present where it was. Counts and sizes are not enough: a missed same-size overwrite passes them. A read or
   list error fails the check. Keys that differ are copied one by one (`mc cp`) and the whole check runs again: a mirror
   pass can miss an object that was overwritten while it was being copied. Shape: `differ` in
   `minio-canary/return-path/app/lib.sh`.
6. Give the Silo pod template the `s3-front` label (MinIO stays without it), resume the writers, read back a restic check, a WAL archive and a new base
   backup. Resume the off-site mirror last, after `rclone sync --dry-run` shows no unexpected deletions.
7. Old MinIO: never gets the label back while Silo is in charge.

## Standby copy in the first week (Silo to old MinIO, through its own Service)

- WAL buckets (`cnpg-backups`, `forge-backups`, `immich-backups`): `mc mirror --watch --preserve --overwrite`, running
  all the time, so the exposure is seconds (asynchronous, not zero).
- Everything: one hourly `mc mirror --preserve --overwrite`, never two at once; record when the last clean pass ended.
  That time, not "one hour", is the recovery point: a pass that runs while restic writes can end inconsistent.
- No `--remove`: a fault or wrong delete on Silo must not reach the copy. Pruned restic packs and expired barman
  backups stay behind; that costs space only. After a failover run `restic unlock` for stale locks.

## If Silo dies

1. First: suspend the off-site mirror in git (`spec.suspend: true` in `minio-offsite-mirror/app/cronjob.yaml`), wait
   until Flux applied it, and delete any running mirror Job. Otherwise `rclone sync` deletes in Azure exactly the
   files that are missing locally.
2. Stop the standby workers and wait until they are gone.
3. Stop barman expiry: in one commit remove `spec.backup.retentionPolicy` from the CNPG clusters
   `database/postgres16` (7d), `devtools/forge-pg` (120d) and `photos/immich-pg` (7d). Check each with
   `kubectl get cluster -n <ns> <name> -o jsonpath='{.spec.backup.retentionPolicy}'` (empty). Put the values back only
   after step 5 succeeded.
4. Open old MinIO (label on its pod template).
5. WAL written to Silo and not yet copied is missing. Point-in-time recovery cannot pass such a gap: take a new base
   backup of every CNPG cluster at once.
6. Keep the Silo volume. If its data is intact, start a fresh Silo on a copy and move the missing WAL across; that
   closes the gap. Run `barman-cloud-check-wal-archive` and a test restore before calling recovery complete.
7. Resume the off-site mirror last, only after both: `rclone sync --dry-run` (same flags as the CronJob) shows no
   deletion of anything still needed, and `restic check` passes on every repository in the `volsync` bucket. Files
   that Azure has and MinIO lacks are copied back first (`rclone copy`).

## Way back with a healthy Silo

1. Suspend the off-site mirror, stop the standby workers and wait, fence Silo.
2. NAS snapshot of both shares.
3. List keys that exist only on old MinIO. Each must be explainable by a delete on Silo; anything else is a write that
   went to the wrong side, copy it first.
4. `mc mirror --preserve --overwrite --remove` Silo to MinIO, then the content check of cut over step 5.
5. Give the MinIO pod template the `s3-front` label (Silo stays without it), resume writers, check, off-site mirror last. Keep the Silo volume a week.

## Gate before a production switch (Argus, all eight proven; until then NO-GO)

Verbatim (point 3 names a script that is now the Job `return-path-1`):

1. omschakelen van beide Services op een canary;
2. schrijven mislukt op beide adressen, ook vanaf de Mini en bij een lopende upload;
3. huidige return-path-test.sh met een schrijver tijdens het kopiëren;
4. uid 1032 op NFS;
5. inhoudscontrole die een overschrijving van gelijke grootte vindt, met duur op volle omvang (68,8 GB, 32655 objecten);
6. versioning en object lock op alle 9 buckets;
7. mc mirror --watch na een herstart met alarm bij stilstand;
8. oefening van "If Silo dies".

## Before

`ceph status` and DSM healthy, the uid 1032 proof on NFS done, image
`docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e238f95c277084ff4ea3d1767cda5cd53739d1405d86f5bb6cfa5022d8f`
pullable on the workers, old image on all workers (`minio-image-restore.md`), change line (risk high), no sound or
vibration between 23:00 and 07:00.
