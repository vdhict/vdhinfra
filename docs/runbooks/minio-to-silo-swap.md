# Runbook: swap MinIO 2024-09-09 for Silo 2026-12-16 on the same datadir

Card tsk-2026-12-20-121 (vault). Drafted 2026-12-21 by Heph. Status: plan, nothing executed on production; the
in-place swap below is withdrawn since 2026-12-22 (see the next section). Production
(`storage/minio`, NFS PV `minio-nfs`, `/volume1/minio`, uid 1032 gid 100) is not touched by this PR.

## What the proofs showed (measured on throwaway data in `minio-canary`, CephFS)

| proof | result |
|---|---|
| objects plain and SSE-S3 (static KMS key env) | Silo reads old data, md5 equal, KMS key status ok, new SSE object ok |
| restic (check --read-data, restore) | Silo reads old repo, sha256 equal, new backup and check ok |
| barman-cloud (backup, WAL, restore, replay) | Silo restores a MinIO-written backup, 12000 rows md5 equal |
| 60 GiB scale, SSE, many small objects, reverse read by old MinIO | not yet run: `minio-canary/fullscale/fullscale.yaml` (inert until wired in) |
| uid 1032 on NFS | not tested: every proof ran on CephFS as uid 26 |

## Does Silo write anything old MinIO cannot read? (research, upstream docs only, source not read)

Established from the Silo docs: same object layout, erasure format and `.minio.sys` layout, "no data copy or metadata
rewrite" on a swap, `xl-single` accepted (our mode). But the docs also say: "subsequent writes can update persistent
metadata in .minio.sys", an older binary is not promised to understand it, releases with persistent IAM revocations
(2026-09-16, 2026-10-18, so inside our tag) "do not support rolling downgrades", and an image-only rollback to MinIO
"is not safe". Silo clears the time-dependent `xlFlagUsesDataDir` bit and keeps a per-bucket usage cache since
2026-12-16. Our 2024-09-09 MinIO is not a stated test baseline. Unknown: format.json and xl.meta versions Silo
writes, config.json rewrite, healing tracker. Sources: https://github.com/pgsty/silo,
https://silo.pigsty.io/compatibility/server/index.md, https://silo.pigsty.io/compatibility/migration/index.md.

**Conclusion: treat a plain image revert after Silo has run as unproven.** The proof that closes this is job
`fullscale-back1` (old MinIO reads everything Silo wrote). The guaranteed way back is the pre-swap snapshot: it loses
whatever was written after the swap, so the window is kept short (see Swap).

## Way back without data loss: Silo on its own volume (preferred, replaces the in-place swap)

Measured 2026-12-22: the in-place swap has no way back. The 60 GiB run passed seed1 and silo1, and back1 FAILED:
old MinIO could not read data written by Silo (`decodeXLHeaders: Unknown xl meta version 3`). So do not mount the
MinIO datadir in Silo. Run Silo next to MinIO on its own volume and move data over S3 only.

Proven the same night with `hack/minio-silo/return-path-test.sh` (throwaway namespace, emptyDir, about 1.2 GiB):
copy MinIO to Silo equal; IAM export and import, user works and stays scoped; new, changed (also same size) and
deleted objects plus a restic backup with forget and prune on Silo; `mc mirror --preserve --overwrite --remove`
back; old MinIO then holds exactly the same objects, SSE-S3 flag intact, `restic check --read-data`, restore and a
new backup pass.

1. Prepare: a new NAS shared folder for Silo (not inside `/volume1/minio`), own PV, own Deployment and Service,
   same root credentials and KMS key. MinIO and its share stay as they are.
2. Copy while production runs: create the buckets with the same encryption, versioning, lifecycle and policies;
   `mc admin cluster iam export` and `import`; `mc mirror --preserve` per bucket. Repeat until the delta is small.
3. Cut over: freeze the writers (no endpoints behind the `minio` Service), last `mc mirror --overwrite --remove`,
   compare counts and sizes (`mc diff`), point the Service at Silo. Keep MinIO at 0 replicas, volume untouched.
4. First week: hourly `mc mirror --preserve --overwrite` from Silo to old MinIO (MinIO up, behind its own Service),
   so that a broken Silo costs at most one hour. Without it the old volume only has the state of the cutover.
5. Way back: freeze the writers, `mc mirror --preserve --overwrite --remove` Silo to MinIO, compare, point the
   Service back. Take a NAS snapshot of `minio` first.

Not proven yet: NFS with uid 1032, duration on 60 GB over NFS (estimate from the 66 MiB/s of the trial: about 16
minutes, derived), buckets with versioning (an object copy keeps current versions only; check `mc version info` per
bucket first), bucket settings export, and barman over the copy path.

## Before (all must be true)

1. `ceph status` HEALTH_OK, 3 OSDs up, no node upgrade running; `ceph df` raw used below 60 %.
2. Full-scale proof run and PASS: wire `./fullscale/fullscale.yaml` into `minio-canary/kustomization.yaml` (own PR),
   read `FULLSCALE-RESULT` lines of seed1, silo1, back1: content-mismatch=0, sse-flag-mismatch=0, missing-from-list=0,
   `back-overall=PASS`. Then remove `./fullscale` from the kustomization again (Flux prunes the PVC; ~180 GiB raw freed).
   If back1 FAILS, rollback is by snapshot only; decide then whether to go on.
3. Uid test on NFS: a canary mounting a NEW Synology shared folder (not a subdirectory of `/volume1/minio`: MinIO
   would see it as a bucket) with the same export options and uid 1032, MinIO then Silo, 1 GiB. Needs DSM (blocked: atlas-ops login).
4. Snapshot: DSM manual snapshot of `minio` (blocked on PR 113 and the DSM login); the nightly one (04:55) is locked 7 days.
   Record the snapshot name in the change line.
5. Image: `docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e23...5022d8f` pullable from all workers (it is
   a different registry from the old image, which exists only in node caches, see `minio-image-restore.md`). The canary
   already pulled it on workers; confirm on each worker that is allowed to run MinIO.
6. Keep a second copy of the KMS key env value in `minio-secret`, unchanged; it is not rotated in this swap.
7. No backup running: VolSync schedules and CNPG archives quiet (`kubectl get replicationsource -A`, last sync times),
   the 04:30 mirror finished. Do it between the mirror and 06:00. No sound or vibration between 23:00 and 07:00.
8. Change line: `./ops/ops change new` (risk high, data path of every backup).

## Swap (one commit)

1. Take the snapshot (before 4). Note `mc admin info` and bucket object counts (`volsync`, `cnpg-backups`, all 8 buckets).
2. One commit in `storage/minio/app/helmrelease.yaml`: image `repository: docker.io/pgsty/silo`, `tag: <tag@digest>`,
   `args: ["silo", "server", "/data", "--console-address", ":9001"]`. Nothing else: same env, same PV, same uid, same
   probes. Do not chown the data (Silo docs).
3. One RWX NFS datadir must never be mounted by two servers: check that the HelmRelease strategy is `Recreate`; if not,
   set it in the same commit.

## Check (read-back on the live system)

- Pod Ready, logs without errors, `mc admin info`, `mc admin kms key status` ok.
- Bucket and object counts equal to the numbers noted before.
- A restic check on one small VolSync repo, `barman-cloud-backup-list` on `cnpg-backups`, a manual VolSync trigger and a
  CNPG WAL switch: all succeed on Silo.
- Metrics (`MINIO_PROMETHEUS_*` kept) and the Vector audit webhook (Loki `{job="minio-audit"}`) still receive data.
- Watch the next nightly VolSync run and the 04:30 mirror before calling it done; keep the snapshot lock.

## Back (in order of preference)

1. Quickly and nothing important written: revert the commit. This works only if old MinIO reads what Silo wrote
   (proof: `fullscale-back1`). If MinIO refuses to start, go to 2 at once, no retry loop.
2. Snapshot restore: scale MinIO to 0 via git, restore the DSM snapshot of `minio` to a new folder, point the PV at it
   (never restore in place first), revert the image commit, start. Objects written after the snapshot are lost: that is
   VolSync and CNPG data the next scheduled run writes again, and the 04:30 mirror is the second copy.
3. Before the swap confirm one worker still has the old image (`talosctl image list`); otherwise `minio-image-restore.md` first.

## Not in this runbook

G1 row a (SSE-S3 by default per bucket) comes after a stable week on Silo, as its own change.
