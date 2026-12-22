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

`hack/minio-silo/return-path-test.sh` (throwaway namespace, emptyDir, about 1.2 GiB, run 2026-12-22 01:30, before the
error handling of the script was tightened; not run again since) showed a sequential round trip: copy to Silo, work on
Silo, copy back with `--overwrite --remove`, old MinIO then holds the same objects, SSE-S3 kept, restic check and
restore pass. It never ran a writer during a copy.

Not proven: the write fence, the standby copy, `mc mirror --watch` against Silo, NFS with uid 1032, 60 GB over NFS,
versioned buckets, bucket settings export, the content check job (not written yet).

## Hard stops (check first)

- A bucket has versioning enabled or suspended with history, object lock or retention (`mc version info`,
  `mc retention info`): an object copy carries current versions only. Stop; this runbook does not cover it.
- No NAS snapshot of the `minio` share, no DSM login, or no free space for a second share.
- A CNPG volume without room to queue WAL for the whole window (`pg_wal` grows while archiving fails).

## Writers

| writer | endpoint | how it stops |
|---|---|---|
| VolSync/restic (18 ReplicationSources) | `minio` | `spec.paused: true` via git, wait for running movers |
| CNPG `database/postgres16`, `devtools/forge-pg`, `photos/immich-pg` | `minio` | cannot be paused: archiving fails and queues locally |
| `ha-twin/ha-twin-export` | `minio` | suspend, wait for active Job |
| Mac Mini backup, rclone | `minio-lb` 172.16.2.245 | stop the job on the Mini; the fence closes the path |
| `storage/minio-offsite-mirror` (reads, but `rclone sync` deletes in Azure) | `minio` | suspend BEFORE any transition, wait for active Job |

Check the list again on the day (`kubectl get replicationsource,cronjob -A`, CNPG clusters).

## Fence a server (used in both directions)

Removing the endpoints of `minio` is not enough: `minio-lb` selects the same pod directly, and open connections and
accepted uploads keep running. So, in this order:

1. Stop the writers above.
2. One commit: neither `minio` nor `minio-lb` selects the server any more (its pod label changes), a
   CiliumNetworkPolicy allows port 9000 of that pod from the migration pod only, and the migration pod reaches it
   through its own Service.
3. The pod is replaced (Recreate). That cuts open connections; an upload that was not acknowledged is retried.
4. Prove it: a request to `minio.storage.svc` and to 172.16.2.245:9000 must fail; the migration Service answers.
   If either endpoint still answers, stop.

## Cut over to Silo

1. Prepare: new NAS shared folder (not inside `/volume1/minio`), own PV, Deployment and Services, same root
   credentials and KMS key. Buckets with the same encryption, lifecycle and policies, `mc admin cluster iam
   export` and `import`.
2. Copy while production runs (`mc mirror --preserve`), repeat until the delta is small. No `--remove`.
3. Suspend the off-site mirror. Fence MinIO.
4. Last `mc mirror --preserve --overwrite --remove`, after listing the keys that exist only on Silo (`mc diff`): there
   should be only objects that were deleted on MinIO during the copy.
5. Content check: SHA-256 of every object on both sides (`mc cat` piped to `sha256sum`), same key lists, encryption
   flag present where it was. Counts and sizes are not enough: a missed same-size overwrite passes them. A read or
   list error fails the check.
6. Point `minio` and `minio-lb` at Silo, resume the writers, read back a restic check, a WAL archive and a new base
   backup. Resume the off-site mirror last, after `rclone sync --dry-run` shows no unexpected deletions.
7. Old MinIO: never selected by `minio` or `minio-lb` again while Silo is in charge.

## Standby copy in the first week (Silo to old MinIO, through its own Service)

- WAL buckets (`cnpg-backups`, `forge-backups`, `immich-backups`): `mc mirror --watch --preserve --overwrite`, running
  all the time, so the exposure is seconds (asynchronous, not zero).
- Everything: one hourly `mc mirror --preserve --overwrite`, never two at once; record when the last clean pass ended.
  That time, not "one hour", is the recovery point: a pass that runs while restic writes can end inconsistent.
- No `--remove`: a fault or wrong delete on Silo must not reach the copy. Pruned restic packs and expired barman
  backups stay behind; that costs space only. After a failover run `restic unlock` for stale locks.

## If Silo dies

1. Stop the standby workers and wait until they are gone. Point the Services at old MinIO.
2. WAL written to Silo and not yet copied is missing. Point-in-time recovery cannot pass such a gap: take a new base
   backup of every CNPG cluster at once, and hold barman retention until it has succeeded.
3. Keep the Silo volume. If its data is intact, start a fresh Silo on a copy and move the missing WAL across; that
   closes the gap. Run `barman-cloud-check-wal-archive` and a test restore before calling recovery complete.

## Way back with a healthy Silo

1. Suspend the off-site mirror, stop the standby workers and wait, fence Silo.
2. NAS snapshot of both shares.
3. List keys that exist only on old MinIO. Each must be explainable by a delete on Silo; anything else is a write that
   went to the wrong side, copy it first.
4. `mc mirror --preserve --overwrite --remove` Silo to MinIO, then the content check of cut over step 5.
5. Point `minio` and `minio-lb` at MinIO, resume writers, check, off-site mirror last. Keep the Silo volume a week.

## Before

`ceph status` and DSM healthy, the uid 1032 proof on NFS done, image
`docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e238f95c277084ff4ea3d1767cda5cd53739d1405d86f5bb6cfa5022d8f`
pullable on the workers, old image on all workers (`minio-image-restore.md`), change line (risk high), no sound or
vibration between 23:00 and 07:00.
