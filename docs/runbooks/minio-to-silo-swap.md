# Runbook: MinIO 2024-09-09 to Silo 2026-12-16, with Silo on its own volume

Card tsk-2026-12-20-121 (vault). Status: plan; all eight gate points proven (point 5 on 2026-12-24), production switch still NO-GO (see "Still to do before a production switch"). Nothing changed on production. The earlier in-place swap on the same
datadir is withdrawn: old MinIO cannot read what Silo wrote, so never mount the MinIO datadir in Silo.

## What the proofs showed (measured on throwaway data in `minio-canary`, CephFS)

| proof | result |
|---|---|
| objects plain and SSE-S3 (static KMS key env) | Silo reads old data, md5 equal, KMS key status ok, new SSE object ok |
| restic (check --read-data, restore) | Silo reads old repo, sha256 equal, new backup and check ok |
| barman-cloud (backup, WAL, restore, replay) | Silo restores a MinIO-written backup, 12000 rows md5 equal |
| 60 GiB scale, then old MinIO reads the same datadir | 2026-12-22: Silo passes, old MinIO FAILS (`Unknown xl meta version 3`) |
| uid 1032 on NFS | 2026-12-23: passes on a new, empty share with small data; another uid refused (point 4) |

## What is proven and what is not

A sequential round trip passed on 2026-12-22 01:30 (emptyDir, about 1.2 GiB): copy to Silo, work on Silo, copy back with
`--overwrite --remove`; old MinIO then holds the same objects, SSE-S3 kept, restic check and restore pass. It never ran a
writer during a copy.

The gate at the end of this file has eight points. Proven on 2026-12-22 (throwaway data in `minio-canary`, except point 6,
which read production), points 4 and 7 and the operator part of 8 on 2026-12-23, point 5 in the night to 2026-12-24:

| point | proof | measured |
|---|---|---|
| 1 | Job `switch-driver-1` (`switch/`), SWITCH=PASS 20:43 | both Services moved to Silo and back by the pod label; 438 and 870 acknowledged writes, 0 lost |
| 2 | the same Job, and `hack/minio-silo/mini-probe.py` on the Mini, MINI=PASS | while fenced 478 to 482 attempts per address in the cluster and 233 and 234 from the Mini, 0 acknowledged; long uploads cut; closed for 139 s and 145 s |
| 3 | Job `return-path-1` (`return-path/`), RETURNPATH=PASS 20:40 | 509 and 493 writes acknowledged during the copies, 0 lost; restic check and restore on old MinIO pass; the content check finds a same-size overwrite |
| 4 | Job `nfs-uid-7`, NFSUID=PASS 2026-12-23 10:43 | as uid 1032 on the new share: 20 of 20 objects equal (10 SSE-S3) after a restart, list and delete pass; uid 65534 refused |
| 5 | Job `nfs-full-1` (`nfs-full/`), FULL=PASS 2026-12-24 00:25 | 32655 objects, 68.8 GB equal on both sides (0 one-side, 0 size, 0 content); the control finds the same-size overwrite; seed 898 s, copy 654 s, check 737 s; share emptied |
| 6 | Job `minio-versioning-check` on production, RESULT=OK 19:34 | 9 buckets, versioning and object lock off on all |
| 7 | Job `mirror-alarm-1` (`mirror-alarm/`), ALARM=PASS, night of 2026-12-23 | `SiloMirrorLagging` after 345 s, `SiloMirrorUnmeasured` after 343 s |
| 8 | Job `silo-dies-1` (`silo-dies/`), DRILL=PASS 2026-12-22 21:08 (data part); Job `operator-drill-1` (`operators/`), DRILL=PASS 2026-12-23 04:16 (operator part) | 6000 rows and 12 files equal after the move to old MinIO |

The Jobs are out of the kustomization again (PR 369 and 379). To repeat one: add its `install.yaml` to
`minio-canary/kustomization.yaml`, read the termination message, take the line out again.

Job `silo-dies-1` is point 8, data part only. It does steps 4 to 7 of "If Silo dies" on the data: Silo is killed while
the standby copy lacks a WAL file and a restic backup, old MinIO takes over, new base backup, missing WAL from a copy of
the Silo volume, missing restic files from off-site, mirror resumed with 0 deletions. Step 2 is only the stopping of a
process. Three controls must notice a fault: the deletions the mirror would do, the recovery that stops at the gap, the
absent restic backup.

Read the termination message of each step; the last one that ran starts with DRILL=PASS or DRILL=FAIL. Read it before
minute 40: then the deadline deletes a hanging pod, result and all. A pod without a result is no PASS. DRILL=PASS proves
the data part only; point 8 stays open until the operator part is proven as well.

Not shown by the drill: step 1 and step 3; the CNPG operator and VolSync (archiving that fails and drains by itself, a
`Backup` that succeeds, recovery into a new cluster under another `serverName`, VolSync carrying on); a write in flight
when Silo fails (here it dies at rest); the move through the Service (the drill changes an address in a file, point 1
covers the Service); Azure (a directory stands in for it); a lost or damaged Silo volume; the Flux steps; the size of
production. It does not use all production images either: the CNPG image is that of `forge-pg` only (`postgres16` runs
16.6-3, `immich-pg` a PostgreSQL 18 image), and the Azure mirror runs rclone 1.69.1 from another image.

All canaries differ from production: CephFS and emptyDir, not NFS with uid 1032 (except points 4 and 5), and small data
(except point 5, which is synthetic and has no writer during the copy). Not proven by any of the eight: export of bucket
settings.

## Hard stops (check first)

- A bucket has versioning enabled or suspended with history, object lock or retention (`mc version info`,
  `mc retention info`): an object copy carries current versions only. Stop; this runbook does not cover it.
- No NAS snapshot of the `minio` share, no DSM login, or no free space for a second share.
- A CNPG volume without room to queue WAL for the whole window (`pg_wal` grows while archiving fails).

## Writers

| writer | endpoint | how it stops |
|---|---|---|
| VolSync/restic (48 ReplicationSources) | `minio` including the internal mypka S3 route | `spec.paused: true` via git, merged while no mover runs ("Pausing VolSync") |
| CNPG `database/postgres16`, `devtools/forge-pg`, `photos/immich-pg` | `minio` | cannot be paused: archiving fails and queues locally |
| `ha-twin/ha-twin-export` | `minio` | suspend, wait for active Job |
| Mac Mini backup, rclone (`com.sheijden.claude-backup`) | `minio-lb` 172.16.2.245 | boot the launchd job out on the Mini (below); the fence closes the path |
| `storage/minio-offsite-mirror` (reads, but `rclone sync` deletes in Azure) | `minio` | suspend BEFORE any transition, wait for active Job |

Check the list again on the day (`kubectl get replicationsource,cronjob -A`, CNPG clusters).

Refresh the historical writer commits on branch `heph/silo-writers-prep` before line 9.
The old pause commit covers only 21 sources. Include every source in `hack/disaster-recovery/lib.sh` and suspend the ha-twin export. Resume
goes in groups, after "open Silo" (below). For the export: wait until no export Job is active.

### Pausing VolSync

Read in the source of VolSync v0.13.1, the version that runs: pausing sets the running mover Job to zero pods. It cuts a
round off, it does not let it finish. So:

- Never wait for "running movers" AFTER the pause: such a Job completes only after resuming. On the hour VolSync still
  makes snapshots and Jobs while paused, without pods; that is normal.
- Choose the moment BEFORE the merge: no pod with label `app.kubernetes.io/created-by=volsync` in phase Running. On
  2026-12-25 rounds started between the hour and 55 minutes after it, so the quiet window is short. Read it again right
  before Flux applies the commit; a round that is cut off is not lost data, it runs again after resuming.
- Paused is proven by: Flux shows the revision, all 48 ReplicationSources have `spec.paused: true`, and no pod with that
  label is Running (`pka-gate-kube get pod -A -l app.kubernetes.io/created-by=volsync`). Pods in phase Succeeded do not
  count.
- A cut-off round can leave a restic lock in its repository. A lock from a cut-off backup stops a later prune, a
  lock from a cut-off prune also stops backups. The mover log then says the repository is locked: `restic unlock` for that repository, after its writers are idle.
- Resume in groups, never all at once: every source that missed its hour starts immediately on a Silo that has just
  opened. First one small source, read a complete round, then the rest.

Mac Mini (launchd, not in git), on `vdhmini01`:

    launchctl bootout gui/$(id -u)/com.sheijden.claude-backup      # stop, before "fence MinIO"
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.sheijden.claude-backup.plist   # resume

The migration pod has a required anti-affinity for the Home Assistant node and a preferred one for database
primaries (every worker runs a database pod, so databases cannot be avoided altogether).

## Which pod the Services select (prepare once, days before)

Before line 2 both Services selected the MinIO pod by name: `minio` (chart: name, instance, component) and `minio-lb`
(name `minio`). A Deployment selector is immutable and stays as it is. The Services move to one extra pod label,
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

A failed Helm upgrade must not open the fence again. By default (`kubernetes/main/cluster/cluster-apps.yaml`) Helm puts
the previous release back when the pod is not Ready in time, and the previous release has the label. So the commit
"no Helm rollback for minio" is merged BEFORE "fence MinIO". Check first: `spec.upgrade.strategy.name` of HelmRelease
`minio` is `RetryOnFailure` and there is no `remediation`. It stays until the standby week is over, then `git revert`.
A patch in the HelmRelease itself does not work, the default is applied over it. Before fencing Silo (way back) the
HelmRelease `silo` needs the same.

Before "open Silo", all of these, else do not merge:

- `MIGRATE=PASS phase=final` of the last run. `final` tests the fence at the start and again after the content check.
- HelmRelease `minio` is Ready on the revision of "fence MinIO", not on an older one and not retrying.
- No pod in `storage` carries `storage.vdhict.nl/s3-front=true`, and both Services have no endpoint.

After "open Silo": exactly one pod carries the label, it is the Silo pod, and both Services show its address. Two pods, or
the MinIO pod: fence again at once, writes were split.

## Cut over to Silo

1. Prepare: new NAS shared folder (not inside `/volume1/minio`), own PV, Deployment and Services, same root
   credentials and KMS key. Buckets with the same encryption, lifecycle and policies, `mc admin cluster iam
   export` and `import`.
2. Copy while production runs (`mc mirror --preserve --overwrite`), repeat until the delta is small. No `--remove`. The
   phase `copy` tries a bucket with errors three times and is FAIL as long as one bucket has errors. Go on only at PASS
   with `buckets with mirror errors: 0` as the last count, otherwise the copy work moves into the write stop.
3. Suspend the off-site mirror. Fence MinIO.
4. Last `mc mirror --preserve --overwrite --remove`, after listing the keys that exist only on Silo (`mc diff`): there
   should be only objects that were deleted on MinIO during the copy.
5. Content check: SHA-256 of every object on both sides (`mc cat` piped to `sha256sum`), same key lists, encryption
   flag present where it was. Counts and sizes are not enough: a missed same-size overwrite passes them. A read or
   list error fails the check. Keys that differ are copied one by one (`mc cp`) and the whole check runs again: a mirror
   pass can miss an object that was overwritten while it was being copied. Shape: `differ` in
   `minio-canary/return-path/app/lib.sh`. After it the fence is tested once more.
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

Built as `storage/silo-standby` (not wired in; `install.yaml` goes into `storage/kustomization.yaml` only AFTER the cut
over, and needs `silo/install.yaml` with its two migration Services): containers `watch` (`watch.sh`), `hourly`
(`pass.sh`) and `marker` (`marker.py`), source `silo-migrate`, destination `minio-migrate`, plus the policy that lets
this pod into the fenced MinIO. Tests: `hack/minio-silo/test_standby.py` (fake `mc`, no server) and
`hack/promtool-tests/silo-standby.test.yaml`. Not run against a real server. The `mc` image has `bash` and `date` (measured
2026-12-24). Before wiring: Argus on the network policy. Way back: take the line out again.

A mirror never removes, so the copy also keeps what was deleted on Silo (see above).

### Alarm on the standby copy (gate point 7)

`marker.py` (`minio-canary/mirror-alarm/app/`) writes the time into every mirrored bucket on Silo each 15 seconds (object
`mirror-marker`) and reads it back from old MinIO. Two alerts, tests in `hack/promtool-tests/silo-mirror.test.yaml`:

| alert | fires when | what to do |
|---|---|---|
| `SiloMirrorLagging` (per bucket) | the newest marker on old MinIO is over 3 minutes old, for 2 minutes | delete the mirror pod: it copies what it missed. Not better in 5 minutes: check both servers |
| `SiloMirrorUnmeasured` | the metric is gone for 5 minutes | check the exporter pod and the PodMonitor |

It measures the copying, not the process: a mirror that hangs but lives is found too. It covers the watched WAL buckets
only. The hourly full pass has its own alarm, `SiloMirrorFullPassStale`: no clean pass (empty bucket list, a failed
mirror or an error line is not clean) for over 2 hours, for 15 minutes. It is tested with promtool only. For production
the three alerts are in `storage/silo-standby/app/prometheusrule.yaml`.

Canary, Job `mirror-alarm-1`, about 42 minutes, by day only: be done, line out again, before 23:00, because the morning
summary counts every warning that starts at night, also one that is routed to nobody. It kills and restarts one of two
mirrors (alarm stays quiet), stalls it with SIGSTOP (alarm fires, clears after a restart), then hides the metric (second
alert fires, clears). The other mirror is the control and must never alarm.

Nobody is told: Alertmanager sends exactly these two alert names, from namespace `minio-canary` only, to receiver `null`.
Check from git, with amtool of the live version: `amtool config routes test` on the `alertmanager.yaml` of
`kube-prometheus-stack/app/alertmanager-secret.yaml` gives `null` for `minio-canary` and `cards` for the same alert from
`storage`. The Flux Kustomization waits for `kube-prometheus-stack`, so the route is applied before the rule. A canary
Job that fails does make a card (`KubeJobFailed`); that is meant.

Reading it. Phase `stall` begins about 15 minutes after the start and lasts 9; the alarm should fire 6 to 7 minutes into
it, so take the first snapshot 22 to 24 minutes after the start. The second can wait until the Job has ended: then the
metric is gone for good.

```bash
G=~/pka-larry-session/bin/pka-gate-kube
$G alerts > am-1.json      # SiloMirrorLagging active, 22 to 24 minutes after the start
$G alerts > am-2.json      # SiloMirrorUnmeasured active, 5 minutes or more after the Job ended
$G get pod -n minio-canary -o json > pod.json
$G prom range 'ALERTS{namespace="minio-canary"}' --since 2h --step 30s > alerts.json
$G prom range 'silo_mirror_marker_timestamp_seconds{namespace="minio-canary"}' --since 2h --step 30s > markers.json
python3 hack/minio-silo/alarm-judge.py pod.json alerts.json markers.json am-1.json am-2.json
```

ALARM=PASS proves: on the live Prometheus the alarm is quiet for a healthy mirror and for a restart of about a minute,
fires for a stall of one bucket and names that bucket, fires when the metric is gone, clears both times, and reached
nobody; after a restart the mirror copied everything it had missed. MIRROR=PASS alone (the message of the Job) says
nothing about the alarm.

It does not prove: that a production alert reaches the team (that is the route to `cards`, shown by amtool only); the
rule for namespace `storage` (a copy with another namespace, test it again); NFS, uid 1032 and production load, where a
large base backup may delay the marker and the 3 minutes may prove too tight; a failing network between two pods (here
everything is on 127.0.0.1); that a hanging mirror recovers by itself (it does not, someone deletes the pod).

Way back: `git revert` of the merge commit. That removes the Job, exporter, rule and PodMonitor (Flux prune) and the
`null` route. After a normal run take only `./mirror-alarm/install.yaml` out of `minio-canary/kustomization.yaml`, also on
FAIL. The route may stay for a repeat; it matches nothing else. No production data or server is touched either way.

## If Silo dies

Without `kubectl`, through commits only: branch `heph/silo-dead` has them in order (mirror and standby out, retention
off, open MinIO, new base backups). Taking an `install.yaml` out makes Flux prune the CronJob or Deployment with its
running pods, so step 1 and 2 below need no `kubectl delete`. Restic locks: set `spec.restic.unlock` of the
ReplicationSource to a new value in git; the next round runs `restic unlock` first and shows that value in
`status.restic.lastUnlocked` (read in the CRD that is live, 2026-12-25). What is not copied yet is lost (steps 5 and 6).


1. First: suspend the off-site mirror in git (`spec.suspend: true` in `minio-offsite-mirror/app/cronjob.yaml`), wait
   until Flux applied it, and delete any running mirror Job. Otherwise `rclone sync` deletes in Azure exactly the
   files that are missing locally.
2. Stop the standby workers and wait until they are gone.
3. Stop barman expiry: in one commit remove `spec.retentionPolicy` from the ObjectStores (barman-cloud plugin) of
   `database/postgres16` (7d), `devtools/forge-pg` (120d) and `photos/immich-pg` (7d), in each database app's
   `objectstore.yaml`. Check each with
   `kubectl get objectstores.barmancloud.cnpg.io -n <ns> -o jsonpath='{.items[*].spec.retentionPolicy}'` (empty). Put
   the values back only after step 5 succeeded.
4. Open old MinIO (label on its pod template).
5. WAL written to Silo and not yet copied is missing. Point-in-time recovery cannot pass such a gap: take a new base
   backup of every CNPG cluster at once.
6. Keep the Silo volume. If its data is intact, start a fresh Silo on a copy and move the missing WAL across; that
   closes the gap. Prove it with a restore from a base backup of before the gap, replayed to the end (not with
   `barman-cloud-check-wal-archive`: that one tests that an archive is still empty).
7. Resume the off-site mirror last, only after both: `rclone sync --dry-run` (same flags as the CronJob) shows no
   deletion of anything still needed, and `restic check` passes on every repository in the `volsync` bucket. Files
   that Azure has and MinIO lacks are copied back first (`rclone copy`).

## Way back with a healthy Silo

Prepared as commits on branch `heph/silo-way-back`, one pull request per commit, in the order of that branch:
stop writers and mirror; standby copy out; fence Silo; Job `silo-migrate-return` (phase `final`, source and destination
swapped); open MinIO; writers on again; mirror on again last, after a trial run. Writes made on Silo come along. The same checks as in the
other direction: `MIGRATE=PASS phase=final` before opening, exactly one pod with the label after it, and here it is
MinIO. The canary proved the method (gate point 3) and `migrate.py` in this direction: Job `migrate-drill-4`, 2026-12-25,
MIGRATE_DRILL=PASS with `back-final` and `back-check` (small made-up data). Not run in this direction on production.

1. Suspend the off-site mirror, stop the standby workers and wait, fence Silo.
2. NAS snapshot of both shares.
3. List keys that exist only on old MinIO. Each must be explainable by a delete on Silo; anything else is a write that
   went to the wrong side, copy it first.
4. `mc mirror --preserve --overwrite --remove` Silo to MinIO, then the content check of cut over step 5.
5. Give the MinIO pod template the `s3-front` label (Silo stays without it), resume writers, check, off-site mirror last. Keep the Silo volume a week.

## Gate before a production switch (Argus: NO-GO until all eight are proven; proven does not mean GO)

Verbatim (point 3 names a script that is now the Job `return-path-1`):

1. omschakelen van beide Services op een canary;
2. schrijven mislukt op beide adressen, ook vanaf de Mini en bij een lopende upload;
3. huidige return-path-test.sh met een schrijver tijdens het kopiëren;
4. uid 1032 op NFS;
5. inhoudscontrole die een overschrijving van gelijke grootte vindt, met duur op volle omvang (68,8 GB, 32655 objecten);
6. versioning en object lock op alle 9 buckets;
7. mc mirror --watch na een herstart met alarm bij stilstand;
8. oefening van "If Silo dies".

### Operator part of the drill (gate point 8)

Job `operator-drill-1` (`minio-canary/operators/`): Silo in front of old MinIO, a throwaway CNPG cluster `drill-pg`
(in-tree barmanObjectStore, like production) and a VolSync ReplicationSource, both pointing at the front Service.
Backup and restic round on Silo, standby copy, then WAL that the copy lacks, Silo scaled to 0. Controls: archiving
fails and queues, a VolSync round does not complete. Then step 3 (retentionPolicy off), label to old MinIO: the queue
drains and the waiting VolSync round completes by themselves, a new Backup succeeds, a new cluster recovers from old
MinIO (6000 rows, md5 equal) and a ReplicationDestination restores 12 files (sha256 equal). Expected 10 to 20
minutes, deadline 45.

Not shown: step 1 (off-site mirror) and steps 4 to 7 (data part), three instances, production size, NFS and uid 1032,
the move by a git commit and Flux, the barman-cloud plugin.

Reading it: `pka-gate-kube get pod -n minio-canary -o json`, pod `operator-drill-1-*`, termination message of
`driver`: `DRILL=PASS step=5-restore`, or `DRILL=FAIL` with the step. A pod without a result is no PASS.

Cleaning up, also after FAIL: take `./operators/install.yaml` out of `minio-canary/kustomization.yaml`. Flux prunes
everything it made; what the driver created (Backups, restored cluster, ReplicationSource and Destination) has the
cluster `drill-pg` as owner and goes with it. Check: `get cluster,backup,replicationsource,pvc -n minio-canary` shows
nothing with `drill` in its name. Never re-run on top of a left-over: remove first, wait, add again.

Alerts: nothing pushes. No PodMonitor, so no CNPG rule sees this cluster; no critical rule matches. Warnings go to
the silent `cards` receiver (amtool on the config in git): `KubeJobFailed` when the Job fails, and always
`VolsyncBackupStale` for `minio-canary/drill-files` about 6 hours after its last round, because VolSync keeps the
series of a deleted source until it restarts; after that restart `VolsyncSourceGone` for up to a day. Both cards are
expected: close them. Run it between 04:00 and 16:00 so the first one does not start at night. One exception to watch:
a Flux Kustomization that stays not ready for 20 minutes (`FluxResourceStuck`) does post to ntfy, so check after the
merge that `minio-canary-operators` is Ready.

### Full size on the NFS share (gate point 5)

Job `nfs-full-1` (`minio-canary/nfs-full/`), synthetic data only, egress closed. Passed on 2026-12-24 and taken out of
the kustomization again; the folder itself runs nothing. Old MinIO gets 32655 objects, 68,800,000,000 bytes (20 of 1 GiB, the rest about 1.45 MB, 2000 of them
SSE-S3) on its own PVC on Ceph; `mc mirror` copies them to Silo as uid 1032 on the share of point 4; the content check
reads every object on both sides (SHA-256, encryption flag, key lists); then the control overwrites one object on Silo
with other bytes of the same size and the whole check runs again, which must name exactly that key. Each step logs its
seconds.

Before:

- Point 4 has passed and `./nfs-uid/install.yaml` is out of `minio-canary/kustomization.yaml` and pruned (both use the
  same PV and PVC names). The share `silo-uid-test` is empty.
- At least 150 GB free on the NAS volume (seed refuses below that); the data takes about 70 GB on the share. The share has no recycle bin and no
  snapshot schedule, otherwise the space does not come back.
- Ceph `HEALTH_OK` (`ceph_health_status` 0): about 206 GB raw, at most 290 GB at the 90Gi quota. No node upgrade or
  database switch running.

Start, at night (NAS load): add `- ./nfs-full/install.yaml` to `minio-canary/kustomization.yaml` and merge. Start
about 23:30, so that the deadline ends it by 04:00, before the off-site mirror of 04:30. Expected 1.5 to 3 hours,
estimated and not measured (writing to old MinIO on CephFS ran at 66 MiB/s on 22-12: about 17 minutes of seeding);
deadline 4.5 hours. A step that waits too long for the one before (a killed container writes nothing) gives up after
2 hours (check: 3 hours), so check still runs, reports FAIL and empties the share.
Nothing pushes or sounds; a failed Job makes a silent `KubeJobFailed` card.

Read: `pka-gate-kube get pod -n minio-canary -o json`, pod `nfs-full-1-*`, termination message of container `check`:
`FULL=PASS` (written only after the share was emptied) or `FULL=FAIL step=...`, with `seed`, `copy <bucket>`, `check` and `control` seconds; progress in the logs
of `seed`, `copy` and `check`. A pod without a result is no PASS.

Clean up, also after FAIL: take `./nfs-full/install.yaml` out again. Flux prunes the Job, the Ceph PVC (reclaim Delete,
space back) and the PV object (the share stays, reclaim Retain). The Job empties the share itself
(`share emptied left=0`). Without that line (deadline, lost pod, start guard) empty the folder `silo-uid-test` by hand
in DSM, the hidden `.minio.sys` included, and nothing outside it. Never re-run on top of left-overs. After point 5:
remove the share and its line in `storage/nfs-admission/app/nfs-guard.yaml`.

Not shown: a writer during the copy (point 3), production buckets and object shapes, the load of the real writers,
barman and restic on this volume.

### Still to do before a production switch

Point 5 passed, so the eight points are proven. Done since: the proofs are read against the barman-cloud plugin (below),
export and import of bucket settings passed on the canary (SETTINGS_DRILL=PASS, 2026-12-24), the migration pod passed
there in both directions (MIGRATE_DRILL=PASS, 2026-12-25), and line 1 of the night list is live (2026-12-27).

NO-GO for lines 6 to 17 stays (Argus, 2026-12-27) until:

- Lines 2 to 5 are merged and checked, each with its own verdict: selectors, fence policies, the NAS share with the Silo
  Deployment, PV and Services, the migration pod with `MIGRATE=PASS phase=settings`.
- Line 6 passed: `MIGRATE=PASS phase=copy` on production.
- The length of the write stop is measured (phase `check` on a large, quiet bucket).
- The standby copy and the mirror alarms for namespace `storage` are reviewed; the standby copy has never run against a
  real server.
- On the day: the hard stops above, the writer list, a fresh NAS snapshot, DSM login, free space, room for WAL.
- A merge stop on `main` for lines 7 to 15 is agreed before the evening.

The share `silo-uid-test` is empty.
- At least 150 GB free on the NAS volume (seed refuses below that); the data takes about 70 GB on the share. The share has no recycle bin and no
  snapshot schedule, otherwise the space does not come back.
- Ceph `HEALTH_OK` (`ceph_health_status` 0): about 206 GB raw, at most 290 GB at the 90Gi quota. No node upgrade or
  database switch running.

Start, at night (NAS load): add `- ./nfs-full/install.yaml` to `minio-canary/kustomization.yaml` and merge. Start
about 23:30, so that the deadline ends it by 04:00, before the off-site mirror of 04:30. Expected 1.5 to 3 hours,
estimated and not measured (writing to old MinIO on CephFS ran at 66 MiB/s on 22-12: about 17 minutes of seeding);
deadline 4.5 hours. A step that waits too long for the one before (a killed container writes nothing) gives up after
2 hours (check: 3 hours), so check still runs, reports FAIL and empties the share.
Nothing pushes or sounds; a failed Job makes a silent `KubeJobFailed` card.

Read: `pka-gate-kube get pod -n minio-canary -o json`, pod `nfs-full-1-*`, termination message of container `check`:
`FULL=PASS` (written only after the share was emptied) or `FULL=FAIL step=...`, with `seed`, `copy <bucket>`, `check` and `control` seconds; progress in the logs
of `seed`, `copy` and `check`. A pod without a result is no PASS.

Clean up, also after FAIL: take `./nfs-full/install.yaml` out again. Flux prunes the Job, the Ceph PVC (reclaim Delete,
space back) and the PV object (the share stays, reclaim Retain). The Job empties the share itself
(`share emptied left=0`). Without that line (deadline, lost pod, start guard) empty the folder `silo-uid-test` by hand
in DSM, the hidden `.minio.sys` included, and nothing outside it. Never re-run on top of left-overs. After point 5:
remove the share and its line in `storage/nfs-admission/app/nfs-guard.yaml`.

Not shown: a writer during the copy (point 3), production buckets and object shapes, the load of the real writers,
barman and restic on this volume.

### Still to do before a production switch

Point 5 passed, so the eight points are proven. NO-GO stays until:

- The proofs are read against the barman-cloud plugin, which production uses now; the drills used the in-tree
  `barmanObjectStore`.
- Argus gives a verdict on the production change itself (the earlier NO-GO covers the switch, the GO was for the design).
- Reviewed, days before (prepared, see "The list for the night"): the `s3-front` label and selectors, the fence policy, the Silo Deployment, PV,
  Services and new NAS share, the standby workers, the mirror alarm for namespace `storage`, the alarm for the hourly
  pass.
- Export and import of bucket settings (encryption, lifecycle, policies) tried; not proven by any point.
- On the day: the hard stops above, the writer list, NAS snapshot, DSM login, free space, room for WAL.

The share `silo-uid-test` is empty. It and its line in `storage/nfs-admission/app/nfs-guard.yaml` can be removed; that
has not been done.

## Bucket settings, IAM and the NAS share: tools (2026-12-24)

`kubernetes/main/apps/minio-canary/bucket-settings/app/bucket_settings.py` (`inventory`, `export`, `import`,
`compare`) goes through `mc admin cluster bucket` and `iam` export and import and compares the two exports entry by
entry, so it covers whatever production has. Proven against a fake `mc` only (`hack/minio-silo/test_bucket_settings.py`).
`iam-info.zip` holds secret keys: mode 600, delete after use.

Steps before the swap, in order:

1. Real-server proof, made-up data: add `./bucket-settings/install.yaml` to `minio-canary/kustomization.yaml` (Argus on
   that head), read `SETTINGS_DRILL=PASS` from the termination message of container `drill`, remove the line again.
2. The Silo manifests and the one `silo-nfs|storage` line of `nfs-guard.yaml` are one pull request (line 4a):
   `hack/ci/test_nfs_guard.py` wants the allow list equal to the volumes in git, so either half alone is red. No
   `silo-nfs|-` line: the volume has a claimRef in git from the start. Nothing is wired in, so it needs no share.
   Share, attended team session, BEFORE line 4b: `python3 hack/minio-silo/silo_share.py create`, then `read` (exit 0).
   It signs in to DSM, so it cannot run from git, the cluster or an unattended run. Back: revert, then `remove`.
   If 4b is merged without the share: the Silo pod cannot mount `/volume1/silo` and stays in `ContainerCreating`, the
   HelmRelease `silo` fails and alerts may follow. MinIO, both Services and all data are not touched. Back: revert 4b.
   Review before 4b (Argus, 2026-12-27) found no network policy limiting Silo egress or Vector ingress.
   Loki splits audit lines by `hostname="silo"` and `hostname="minio"`. After the swap all production audit has
   `hostname="silo"`. Silo deliberately uses MinIO's public URLs because they will be correct after the swap.
   Until then, do not log in to Silo's console. Login would go to MinIO. Silo intentionally shares MinIO's root
   account from `minio-secret` because both serve the same data.
3. Production inventory (read only): a Job with the production root credential runs `inventory`; Argus first.
4. Before the first copy, Silo still empty (phase `settings`): `export` from `minio-migrate`, `import` into `silo-migrate`, then `compare`
   must give SETTINGS=PASS before the first object is written (default encryption must be there). Back: MinIO is not
   changed by any of this; drop the Silo share content and keep the Services on MinIO.

## Proofs read against the barman-cloud plugin (2026-12-24)

Production: plugin v0.16.0, whose sidecar pins barman 3.20.1 and boto3 1.43.126 (upstream
`containers/sidecar-requirements.txt`). ObjectStores `postgres16`, `forge-pg`, `immich-pg`: endpoint the `minio`
Service, gzip, no `encryption`, no tags, retention 7d, 120d, 7d. Calls read in `barman/cloud_providers/aws_s3.py` of
that version (from the code, not from a trace):

| S3 call | used for | covered on Silo |
|---|---|---|
| HeadBucket, ListObjectsV2 | connection test, backup list, restore | yes, older barman CLI (`canary/barman.yaml`) |
| PutObject, multipart (create, part, complete) | WAL, backup data and info | yes for small data, older CLI and older boto3 |
| AbortMultipartUpload | failed backup | no |
| GetObject | restore, WAL restore | yes, older CLI |
| PutObject with `If-None-Match: *` | only with fail-if-exists | no; whether the plugin path asks for it is not traced |
| DeleteObjects, DeleteObject | retention (`barman-cloud-backup-delete`) | NO: no proof ever deleted; the operator drill took retentionPolicy away |
| HeadObject (object lock) | delete with lock check | not used: no bucket has object lock |

The plugin sends no server-side-encryption header, so encryption comes from the bucket default only: Silo needs the
same default encryption per bucket BEFORE the first write.

The table is what the code said before the sidecar canary ran; that run (Job `plugin-sidecar-2`, SIDECAR=PASS, night
of 2026-12-24) has since proven multipart on the base backup, `barman-cloud-backup-delete` with DeleteObjects, abort,
restore and SSE from the bucket default. WAL files went without multipart.

## Migration pod and cut-over commits (branch `heph/silo-cutover-prep`, not merged)

`storage/silo-migrate` (not wired in): Job `silo-migrate-<phase>`, label `silo-migrate`, script `migrate.py`, tests
`hack/minio-silo/test_migrate.py` (fake server). Not run against a real server: before production it needs a canary run
and Argus. Next phase = change the Job name and `PHASE` together. Result line: `MIGRATE=PASS phase=...`.

### The list for the night

The only order that counts. One pull request per line, made from the commits named by title on `heph/silo-writers-prep`.
Never merge the branch as a whole: that switches every step on at once. After every merge wait until Flux shows that
revision before the next one; `deploy` always jumps to the newest `main`, so nobody else merges during lines 7 to 15.
"Back" is what undoes the switch from that line. Durations are estimates, not measured, unless it says so.

| line | when | pull request (commits) | read before going on | back |
|---|---|---|---|---|
| 1 | days before | "s3-front pod label" with "memory limit 2Gi" of minio | MinIO Ready, label on its pod (one restart) | revert |
| 2 | days before | "reach S3 by the s3-front label" with "both Services select" | both Services show the MinIO pod; a VolSync round of a mover with its own network policy (`ntfy`, `vikunja` or `family-ai`) passes; WAL archiving of `immich-pg` works | revert |
| 3 | days before | "fence policies" | MinIO still serves | revert |
| 4a | days before | "Silo manifests" with "allow the silo share", "one silo-nfs line", "standby copy ... not wired in", "HOME and a writable /tmp". Nothing wired in: no Silo object is made | render of `storage` unchanged; Flux Ready; MinIO pod not restarted | revert |
| 4b | days before, share exists | "wire silo and migration Services" (`silo/install.yaml` in `storage/kustomization.yaml`) | Silo Ready, no label on it | revert (Flux prunes Silo; the PV is Retain, the share stays) |
| 5 | days before | "migration pod ... not wired in" with "final checks the fence again", "keep the pod off", "wire the migration pod, phase settings" | `MIGRATE=PASS phase=settings` | revert, empty the share |
| 6 | night before | "phase copy" | `MIGRATE=PASS phase=copy`, last error count 0 | revert |
| 7 | evening | "no Helm rollback for minio" with "no rollback for silo either" | strategy `RetryOnFailure` on both HelmReleases; fresh NAS snapshot | revert |
| 8 | evening | "minio-offsite-mirror: suspend" | no active mirror Job | revert |
| 9 | quiet moment | "pause all sources" with "ha-twin: suspend"; Mac Mini job out | "Pausing VolSync", no export Job active | revert |
| 10 | write stop starts | "fence MinIO" | both addresses refuse, also from the Mini | revert lines 10, 9, 8: MinIO is unchanged |
| 11 | write stop | "phase final"; when it fails: read why, then "reserve Job final-2" | `MIGRATE=PASS phase=final`, checks before "open Silo" | as line 10 |
| 12 | write stop ends | "open Silo" | exactly one pod with the label, and it is Silo; WAL archiving works | **from here only the way back below** |
| 13 | directly after | "one new base backup each" | three Backups `*-silo-1` completed | way back |
| 14 | directly after | "wire the standby copy" | markers move, a full pass ends clean | way back |
| 15 | after that | "resume group 1", then 2, then 3, then "ha-twin: resume"; Mac Mini job back in | per group a complete round | way back |
| 16 | last | "trial run without writes" | `MIRROR_DRYRUN=PASS`, every delete explainable | way back |
| 17 | last | "minio-offsite-mirror: resume" | next nightly round passes | way back |

Making the pull requests: line 1 also brings this runbook as a whole from the branch. Later commits touch it too and
conflict there; keep the version of the branch. Tried on 2026-12-25 on `main` of that morning, all 17 lines in this
order: no other conflict, and after each line `test_nfs_guard.py`, `test_migrate.py` and `kustomize build` of `storage` pass.

The point of no simple return is the merge of line 12, not the resuming of the writers: the databases cannot be paused
and archive to Silo the moment it opens. Up to line 11 going back is opening MinIO again, nothing is lost.

If line 11 has no PASS at the agreed end time, go back; do not stretch the write stop. The length of the write stop is not
measured: `migrate.py` starts `mc` four times per object, over 130,000 processes for production. Measure phase `check`
on a large, quiet bucket first. The daily database backups start at 02:30, so aim to be past line 12 before that.
The settings go before the first copy, so default encryption is there before the first object; `final` compares them
again. No changes to MinIO users, keys or buckets between lines 5 and 12.

`mc` image (measured 2026-12-24, file list of the pinned digest): `bash`, `sh`, `date`, `sha256sum`, `sleep`, `mv` present.

## Production commits, prepared on branch `heph/silo-switch-prep` (not merged)

One pull request per commit, in the order of this table (cherry-pick: in the branch the fence commit comes last); merge nothing before the GO. A merge of the whole branch would do all steps
at once. Way back is `git revert` of that one commit, newest first.

| step | commit | effect | way back |
|---|---|---|---|
| 1 | s3-front pod label | MinIO restarts, short S3 outage | revert: second restart. Only after steps 2 to 4 are reverted |
| 2 | network policies on the label (10 files) | none while MinIO carries the label | revert, no restart |
| 3 | both Services on the label | none; check both EndpointSlices | revert, no restart |
| 4 | fence policies | none while the label is there; without it port 9000 is closed | revert first of all |
| 5 | `storage/silo` manifests | nothing: not in `storage/kustomization.yaml` | revert |

Step 2 found more than "Which pod the Services select" lists: `restore-proef`, `minio-iam-rest`,
`minio-versioning-check`, `ntfy` and `vikunja`; line 2 of the night list added `minio-swap-inventory`.

Prepared since, also not wired in: `minio-migrate` and `silo-migrate` (`storage/silo/app/services-migrate.yaml`) and the
standby copy with its alarms (`storage/silo-standby`, see "Standby copy").

Prepared later on `heph/silo-cutover-prep` and `heph/silo-writers-prep` (not merged): the line `silo/install.yaml` in
`storage/kustomization.yaml`, the migration pod and the cut-over commits. In git on `main` since line 4a, not wired in: Silo, the migration Services and the standby copy. Not made (not measured
since 2026-12-25): the NAS share `/volume1/silo`.

Review before 4b complete. No network policy limits Silo egress or Vector ingress (Argus, 2026-12-27).
Loki distinguishes `hostname="minio"` from `hostname="silo"`. All production audit uses `hostname="silo"` after the swap.
Silo keeps MinIO's public URLs for the swap. Do not log in to Silo's console beforehand because login goes to MinIO.
Both servers intentionally use the same root account from `minio-secret` for the same data.

## Before

`ceph status` and DSM healthy, the uid 1032 proof on NFS done, image
`docker.io/pgsty/silo:RELEASE.2026-12-16T00-00-00Z@sha256:e4c99e238f95c277084ff4ea3d1767cda5cd53739d1405d86f5bb6cfa5022d8f`
pullable on the workers, old image on all workers (`minio-image-restore.md`), change line (risk high), no sound or
vibration between 23:00 and 07:00.
