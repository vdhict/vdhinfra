# NAS share family-photos (Immich originals): change plan, not executed

tsk-2026-09-26-005, tsk-2026-09-15-017, tsk-2026-12-20-121. Script: `hack/ops/nas-family-photos-plan.py`
(dry-run by default), test: `hack/ops/test-nas-family-photos-plan.py` (offline, fake DSM).

## Measured 2026-12-21 (read-only, atlas-ops through `chg-2026-10-21-001-dsm.sh`)

- Volume 1: Btrfs, SHR with 1-disk protection, status normal, 10.9 TiB free of 34.9 TiB (31.3 %). The alert floor is 20 %.
- NFS: enabled, v4.1 on, 23 shares in total (the snapshot-lock job knows 19; downloads, Plex, ActiveBackupforBusiness
  and vdhnblin01-backup are not in its list).
- Rules with squash: minio and cluster per node IP (.81 .82 .83), minio `root`, cluster `all_guest`; DATA and BACKUP
  `root` for the /24; MULTIMEDIA and RESOURCES `all_admin`; clusterbackup `all_admin`. All rw, AUTH_SYS only.
  Shares not named have no NFS rule. No `family-photos` share exists yet.
- Local DSM users: 11, no user quota anywhere; one share quota (vdhnblin01-backup, 200 GiB).
- Snapshots of minio: 3 scheduled ones (19, 20 and 21 December 04:55), all worm-locked; Snapshot Replication plans
  (SYNO.DR.Plan list): none. The offsite copy of minio is the cluster CronJob `minio-offsite-mirror`.

## Plan (all steps in the script; each has a read-back, the first failure stops the run)

| Step | Call | Read-back |
|---|---|---|
| 1 | `SYNO.Core.Share create` family-photos on /volume1 | share in list |
| 2 | `SYNO.Core.FileServ.NFS.SharePrivilege save`: .81 .82 .83, rw, squash `all_admin`, sync | `load` equals |
| 3 | `SYNO.Core.Share.Snapshot set_schedule` daily 04:55 | `get_schedule` |
| 4 | `SYNO.DisasterRecovery.Retention set` 14 daily + 8 weekly | `get` |
| 5 | `SYNO.Core.Share.Snapshot create` one unlocked manual snapshot | in `list` |

Uid: with `all_admin` every client uid maps to DSM admin, so the Immich pod keeps its non-root uid and no DSM user
is created. Creating a user or group is outside the script on purpose (the 21-12 morning lockout came from a group change).
Steps 1, 3, 4 and 5 are shapes from the DSM web UI and the nas-snapshots runbook, not yet proven: hence the canary.

## Run order

1. `python3 -I hack/ops/nas-family-photos-plan.py --preflight` (read-only; at most 2 logins).
2. Canary: `... --share fp-canary --execute`; mount from one node and write and read a test file; isolation check:
   `SYNO.Core.Share.Permission list_by_user` for a non-admin user must not show the share as rw. Rollback proof, in this
   order: (a) with the test file still there run `... --share fp-canary --rollback --execute` and expect
   `REFUSED: the share holds data` (exit 1, share kept); (b) remove the test file on the mount and check the share is
   empty (usage 0); (c) run the rollback again, now it deletes the script's own snapshot, the rules and the share.
   Only `fp-canary` and `family-photos` are accepted as names; `--preflight` and `--execute` are separate commands.
3. Real share: `... --execute`, then bind the Immich helmrelease (README-canary points 1 to 3), then add `family-photos` to
   SHARES in `nas-snapshot-lock.py` only after the first scheduled snapshot exists (otherwise the job reports a failure).

## Way back

`--rollback --execute` removes the manual snapshot the script made itself (never scheduled or other ones; it refuses when those exist), the NFS rules and the share. It refuses a share with data
(the photos are Sander's data) and one with a worm-locked snapshot (expires after 7 days). Never use
`synogroup --member` on administrators.
