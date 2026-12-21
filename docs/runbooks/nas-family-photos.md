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
| 5 | `SYNO.Core.Share.Permission set` (local_group): administrators loses its default rw | `list` shows no group with access |
| 6 | `SYNO.Core.Share.Permission set` (local_user): only sheijden and admin rw (NFS `all_admin` maps to admin) | `list` shows exactly those two |
| 7 | `SYNO.Core.Share.Snapshot create` one unlocked manual snapshot | in `list` |

Shapes proven on the real NAS with fp-canary on 2026-12-21 (the first guesses failed): `set_schedule` needs `task_id=-1`
and the full schedule object (short form: code 403); retention `set` needs all adv fields (short form: code 1001).
Steps 5 and 6 change share permissions only, never users or groups; the administrators group kept its five members
(admin, plex, sheijden, homeassistant, atlas-ops), read back before and after. `share_quota_used` is in MB (minio 62624).
NFS proof: Job fp-write (uid 1500) wrote 60 MB, hashes equal, file owner mapped to 1024:100 (admin), so the squash holds.
Rollback proof (a): refused with data present (exit 1, share kept).

Uid: with `all_admin` every client uid maps to DSM admin, so the Immich pod keeps its non-root uid and no DSM user
is created. Creating a user or group is outside the script on purpose (the 21-12 morning lockout came from a group change).
Steps 1, 3, 4 and 5 are shapes from the DSM web UI and the nas-snapshots runbook, not yet proven: hence the canary.

## Run order

1. `python3 -I hack/ops/nas-family-photos-plan.py --preflight` (read-only; at most 2 logins).
2. Canary: first read the real unit of `share_quota_used` (a read-only `SYNO.Core.Share list` with
   `additional=["share_quota"]` on a share with known size; do not assume bytes, it may be MB). Then
   `... --share fp-canary --execute`; mount from one node and write and read a test file of at least 50 MB (a smaller
   file may round to 0 in the usage field and the refusal proof would prove nothing); isolation check:
   `SYNO.Core.Share.Permission list_by_user` for a non-admin user must not show the share as rw. Rollback proof, in this
   order: (a) with the 50 MB file still there run `... --share fp-canary --rollback --execute` and expect
   `REFUSED: the share holds data or its usage is not exactly 0` (exit 1, share kept); if it does NOT refuse, stop and
   fix the script before anything else; (b) remove the test file on the mount and check the share is
   empty (usage exactly 0); (c) run the rollback again: it deletes the script's own snapshot, removes the NFS rules,
   checks usage and snapshots once more, and only then deletes the share. Use during that last check: it stops, puts the
   old rules back (or says to restore them by hand) and keeps the share.
   Only `fp-canary` and `family-photos` are accepted as names; `--preflight` and `--execute` are separate commands.
   `--rollback` without `--execute` prints the way-back plan, not the create plan.
3. Real share: `... --execute`, then bind the Immich helmrelease (README-canary points 1 to 3), then add `family-photos` to
   SHARES in `nas-snapshot-lock.py` only after the first scheduled snapshot exists (otherwise the job reports a failure).

## Way back

The script never removes `family-photos`: `--rollback` is accepted for `fp-canary` only; for `family-photos` it
refuses before any contact with the NAS. An empty share left standing is harmless. Removing it is done by hand in DSM
(Control Panel, Shared Folder) after someone has looked at what is in it. Never use `synogroup --member` on
administrators.

`--share fp-canary --rollback --execute` removes the manual snapshot the script made itself (never scheduled or other
ones; it refuses when those exist), the NFS rules and the share. It refuses a share with data and one with a
worm-locked snapshot (expires after 7 days). Usage counts as empty only when DSM returns a real number that is exactly 0
(no text, no boolean). It keeps the old NFS rule list before removing it; on any failure or exception after the removal
it puts exactly that list back, reads it back, and prints the manual restore steps if the read-back differs.
