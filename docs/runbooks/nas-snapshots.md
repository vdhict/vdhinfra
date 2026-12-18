# NAS Btrfs snapshots (vdhnas01)

wq-323, chg-2026-12-16-014. Snapshot Replication 7.4.7-1859 (plus Replication Service 1.3.0) on DSM 7.3.2.
Snapshots are not a second copy: they live on the same volume (AGR-043, no offsite).

## What runs

- **Shares (19):** DATA, VDHICT, homes, photo, minio, applications, BACKUP, NetBackup, docker, MULTIMEDIA,
  cluster, AITeam, RESOURCES, web, web_packages, FTP, music, video, clusterbackup.
- **No snapshots (replaceable):** downloads, Plex, ActiveBackupforBusiness (it keeps its own versions).
- **Schedule:** daily 04:55 local time (Europe/Amsterdam, NTP); one DSM task per share.
- **Retention:** advanced policy, 14 daily + 8 weekly (`policyType 128`, `advPolicyType 12`).
- **Hidden:** `enable_snapshot_browsing=false`, so no `#snapshot` directory on NFS, SMB or File Station.
- **Immutable (WORM):** 7 days, applied **per snapshot after it is taken** (inc-2026-12-18-001). The share-level
  lock (`set_worm_lock`) is **off** on all 19 shares: with it on, Snapshot Replication 7.4.7 silently takes no
  scheduled snapshot (no log, no notification). The job `hack/ops/nas-snapshot-lock.py` (Mini launchd
  `com.sander.pka-nas-snapshot-lock`, daily 05:00 + 05:20, own `DSM_STATE_DIR`/port) locks every scheduled snapshot of the last 24 h for 7 days and
  fails (exit 1, pka-alert wire `nas-snapshot-lock`, silent at night) when a share has no scheduled snapshot in the
  last 24 h. Between 04:55 and the 05:00 lock run a snapshot is deletable by an admin. Until expiry no admin can delete a
  locked snapshot, not even `atlas-ops`. Manual snapshots: set `lock=true` to keep them out of retention.
- **Free-space floor:** PrometheusRule `observability/nas-capacity-rules`. `raidFreeSize/raidTotalSize` on Volume 1
  warns below 20 % and goes critical below 15 % (for 1 h). Alongside it: the DSM Storage Manager low-capacity
  notification. There is no root Task Scheduler guard (Argus dropped it).

## API (atlas-ops, `hack/ops/chg-2026-10-21-001-dsm.sh`)

Log in with `dsm.sh login` and finish with `dsm.sh logout`. Never print the password or the sid.

| Read | Call |
|---|---|
| schedule | `SYNO.Core.Share.Snapshot 1 get_schedule name=<share>` |
| retention | `SYNO.DisasterRecovery.Retention 1 get type=Share name=<share>` |
| immutable | `SYNO.DisasterRecovery.Retention 1 get_worm_lock type=Share name=<share>` |
| snapshots | `SYNO.Core.Share.Snapshot 2 list name=<share> offset=0 limit=-1 additional='["desc","lock","worm_lock"]'` |
| lock one snapshot | `SYNO.Core.Share.Snapshot 1 set name=<share> snapshot=<GMT+01-...> snapinfo='{"worm_lock":true,"worm_lock_day":7}'` |
| usage | `SYNO.Snap.Usage.Share 1 start share_name=<share> range='{"range_start":<epoch>,"range_end":<epoch>}'`, then `get_report share_name=<share>` (`accum_usage` per snapshot, bytes) |

## Single-file restore (preferred)

Hidden snapshots cannot be reached through File Station. Make one share browsable for as short a time as possible,
copy the file out, and hide the snapshots again. The canary on 2026-12-16 kept browsing on for 7 s.

1. Turn browsing on: `SYNO.Core.Share.Snapshot 1 set_share_conf name=<share> sharesnapinfo='{"enable_snapshot_browsing":true}'`.
2. Copy the file out of the snapshot:
   `SYNO.FileStation.CopyMove 3 start path='["/<share>/#snapshot/<GMT+01-YYYY.MM.DD-HH.MM.SS>/<file>"]' dest_folder_path=/<share>/<dir> overwrite=false remove_src=false`.
   Poll `status taskid=...` until it reports finished.
3. Turn browsing off with the same call and `false`, then read it back with `get_share_conf`.
4. Verify the restored file. For minio, also run the checks in the minio rule below.

A whole-share rollback (Snapshot Replication "Restore to this snapshot") is a last resort. Let it take its
"snapshot before restore" first.

## minio restore rule (Argus, wq-323)

The `minio` share is the MinIO data root (PV `minio-nfs`, `/volume1/minio`). The `minio-offsite-mirror` CronJob runs
`rclone sync` to Azure, and sync **deletes at the destination** whatever is missing locally.

- **Never roll back the whole minio share while MinIO is running.**
- Before any whole-share rollback, do both of these first:
  1. `kubectl -n storage scale deploy/minio --replicas=0` (check the name with `kubectl -n storage get deploy`);
  2. `kubectl -n storage patch cronjob minio-offsite-mirror -p '{"spec":{"suspend":true}}'`.
  Otherwise the next mirror run pushes the older state and deletes newer objects in Azure.
- Prefer single-object restores (above) into a scratch location, then check:
  - restic/VolSync repos: `restic check`;
  - CNPG barman: `barman-cloud-check-wal-archive`.
- Afterwards scale MinIO back up, unsuspend the CronJob, and watch the first mirror run.
- The minio share has its recycle bin on. That is left as is; Argus advised turning it off, and that decision is open.

## Critical free space (alert `NASVolumeFreeSpaceCritical`)

1. **Pause the schedules and delete nothing.** For each share run
   `SYNO.Core.Share.Snapshot 1 set_schedule name=<share> task_id=<tid> enable_snapshot_schedule=false schedule=<current>`.
   Take `tid` and `schedule` from `get_schedule`.
2. Never try to delete immutable or locked snapshots. Immutable snapshots cannot be deleted, and the space they hold
   comes back after the 7-day expiry.
3. Measure `Snap.Usage` per share and report which shares churn. MULTIMEDIA is under watch: more than 5 GB/day
   means its snapshots go off (Larry, wq-323).
4. Deleting non-immutable snapshots, or any user data, is a decision for Sander (irreversible deletion of his data).

## Rollback of the snapshot setup

- Turn the schedules off per share (as in step 1 above). Retention stops with them.
- Immutable snapshots expire 7 days after they were taken. After that, retention or a manual delete frees the space.
- Uninstalling the package does **not** delete snapshots.

## Privacy

Anything deleted from a snapshotted share stays recoverable by NAS admins for up to 8 weeks. During the 7-day
immutable window it cannot be purged at all. To erase something for real, delete the affected snapshots after the
immutable window, or exclude that share.

## Lock job (inc-2026-12-18-001)

- `python3 -I hack/ops/nas-snapshot-lock.py --dry-run` lists what it would lock (read-only); `--share <name>` limits it.
- Offline tests: `python3 -I hack/ops/test-nas-snapshot-lock.py` (fake DSM; dry-run, lock, idempotence, missing
  snapshot, readback failure, login failure).
- Runs on the Mini because the `atlas-ops` login needs a live TOTP from 1Password (via Connect, `dsm.sh`); a cluster
  CronJob would need the TOTP seed in a Kubernetes Secret.
- Rollback: `launchctl bootout gui/$(id -u)/com.sander.pka-nas-snapshot-lock`. Locked snapshots stay locked until expiry.
