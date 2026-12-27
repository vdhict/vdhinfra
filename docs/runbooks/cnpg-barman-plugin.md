# Runbook: CNPG from in-tree barmanObjectStore to the barman-cloud plugin

Card tsk-2026-12-21-960. Written 2026-12-21 by Heph. Status (2026-12-23): executed. `forge-pg`, `immich-pg` and
`postgres16` run on the plugin (PRs 356, 360, 376, 377); each had a completed `method: plugin` backup after the switch
and at its first scheduled run on 2026-12-23. Each primary was away about 3.5 minutes (180 s smart shutdown).
Still open: a restore proof per database on the live cluster. The sections on order and switching below stay as the
recipe for a new cluster or for going back.

## Facts

- In use: `postgres16` (database), `forge-pg` (devtools), `immich-pg` (photos). The two `pp-dotnet-pg` lab clusters
  have no backup configured at all, so there is nothing to migrate there.
- The in-tree support is removed in CNPG 1.32.0. 1.32 was not released on 2026-12-21 (latest 1.31.0). The plugin runs
  on 1.30, so this migration does not wait for 1.32. Do it before any upgrade to 1.32.
- The switch is a rolling restart of the database pods (30 to 60 s in the proof, about 3.5 minutes per primary on the
  real clusters). Ask first if that reaches the family (lldap, Authelia, Home Assistant sit on postgres16).
- `.status.lastSuccessfulBackup` and the `cnpg_collector_*backup*` metrics freeze after the switch. Use
  `barman_cloud_cloudnative_pg_io_*` and the ObjectStore `.status.serverRecoveryWindow`. The alerts read these.
  `hack/ops/chg-2026-11-28-109-postcheck.sh` and `cluster-health` `collect_postgres.sh` read the ObjectStore for plugin
  clusters and the Cluster status for the others (test `hack/ci/test_cnpg_status_readers.py`).

## Order (one change each, smallest blast radius first)

1. Plugin (commit 1). Gate: `kubectl -n database rollout status deploy/plugin-barman-cloud`, CRD
   `objectstores.barmancloud.cnpg.io` present, all clusters untouched (same pod UIDs).
2. immich-pg (commit 3), 3. forge-pg (commit 4), 4. postgres16 (commit 2). The commits do not touch each other's
   database; cherry-pick them one per PR.

## Per database

Set `NS` and `C` (database/postgres16, devtools/forge-pg, photos/immich-pg).

Before:

1. `kubectl get --raw /readyz/etcd`, Ceph `HEALTH_OK`, cluster Ready, `ContinuousArchiving=True`.
2. On-demand in-tree Backup, wait for `completed`, note the backup id.
3. Note a row count and checksum of one stable table, and `.status.firstRecoverabilityPoint`.
4. PVC snapshot (VolumeSnapshot) of the data PVC.

Switch: merge the commit, `flux reconcile`. ObjectStore, Cluster and ScheduledBackup change in one apply.

Check (all must hold, else roll back):

- every instance pod 2/2 with the `plugin-barman-cloud` sidecar, cluster Ready;
- `ContinuousArchiving=True`, and `last_archived_time` moves after `select pg_switch_wal()`. A few failed archive
  attempts during the restart itself are normal (proof: 0 to 6), they must stop;
- one Backup with `method: plugin` completes and the old backup ids are still listed;
- sidecar log has no `MissingContentMD5` and no level error;
- restore proof: a temporary 1-instance cluster in the same namespace, `bootstrap.recovery` from
  `externalClusters[].plugin` (barmanObjectName and serverName = cluster name), no `plugins` of its own, so it never
  writes to the archive. Compare the checksum, delete the cluster. Not in forge-pg's quota without checking room.

## Rollback, always in two steps

Never a plain `git revert` of a database commit: it also removes `objectstore.yaml`, Flux prunes the ObjectStore while
pods still run the sidecar that reads it.

Step 1, back to in-tree, ObjectStore stays:

```bash
git revert --no-commit <sha>
git checkout HEAD -- <app>/objectstore.yaml <app>/kustomization.yaml   # <app>: the database's app directory
git commit -m "<cluster>: back to in-tree backup, ObjectStore kept (step 1 of 2)"
```

Gate: no pod of the cluster has `plugin-barman-cloud` anymore, cluster Ready, `ContinuousArchiving=True`, one in-tree
Backup completed (25 to 26 s for the restart in the proof; restore after rollback matched).

Step 2, a separate merge after the gate: delete `objectstore.yaml` and its line in `kustomization.yaml`.

The path and server name are the same both ways, so in-tree reads what the plugin wrote. A rollback does NOT bring back
recovery points that retention already deleted. Remove the plugin (commit 1) only when no cluster uses it.

## Timing and watch

- Never switch or roll back between 02:30 and 03:10 UTC (03:30 to 04:10 Dutch winter time, 04:30 to 05:10 in
  summer), the daily backups: postgres16 02:30 UTC (03:30 NL), immich 02:40 UTC (03:40 NL), forge 03:10 UTC
  (04:10 NL). NL times in this line are winter time.
- immich-pg has 5 Gi. A hanging rollout stops WAL archiving and WAL piles up on that volume. Before the switch read
  `kubectl -n photos exec immich-pg-1 -c postgres -- df -h /var/lib/postgresql/data`; when the pod is not 2/2 and
  archiving within 10 minutes, roll back, do not wait for the disk.
- After every switch these series must exist for the cluster in Prometheus, else the alerts are blind:
  `barman_cloud_cloudnative_pg_io_first_recoverability_point{job="<ns>/<cluster>"}` and
  `barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{job="<ns>/<cluster>"}` (after the first plugin backup).

## Plugin rights and images

The chart's cluster-wide rule on Secrets is replaced by RoleBindings in database, devtools and photos plus
`WATCH_NAMESPACE`. A new namespace with an ObjectStore needs both. A NetworkPolicy lets only the CNPG operator reach
the plugin on TCP 9090 (`hack/ops/tsk-960-plugin-netpol-test.sh`, kind).

On a chart upgrade, in the same PR: move BOTH pinned tags with their digests in the HelmRelease (`image.tag` and
`sidecarImage.tag`; a chart bump alone keeps the old images) and compare the chart's ClusterRole with `app/rbac.yaml`.

### Accepted risk: CVE findings in the plugin images

grype 0.124.0, 2026-12-22, v0.16.0: plugin 1 Critical, 15 High (Go stdlib, golang.org/x/net, glibc; fixed upstream,
not yet in a plugin release); sidecar 5 Critical, 120 High (among them Debian python3.13, marked wont-fix, and the same
Go stdlib finding).

Argus' assessment (check of 2026-12-22 on head 7d9740ba): acceptable, not a blocker. He scanned himself and got the
same counts; v0.16.0 is the newest release (measured).

- CVE-2026-19445 (Critical, Python): hits a TLS server with `sni_callback`; barman is only a client here (derived).
- GO-2026-6612 (Critical, Go HTTP/2 server): the sidecar listens on a unix socket only and port 9090 of the plugin
  requires a client certificate (read in the source); at most an outage, no data leak (derived).
- High, expat and tarfile: only with malicious content from our own MinIO; whoever controls that already has the
  database backups (derived).
- High, krb5, sqlite and OpenSSL (QUIC, CMS): functions not called in this use (derived).
- Not every High finding was judged one by one.
- Conditions: record the accepted risk, rescan at every release, move both pinned tags on a chart upgrade.

Rescan both images at EVERY plugin release, and before the upgrade merges:
`grype registry:ghcr.io/cloudnative-pg/plugin-barman-cloud:<tag>@<digest>` (same for `-sidecar`). Put the new counts
and date here; a new finding that is reachable over the network reopens this acceptance.

## Retention

The team chose **120d** for forge-pg (tsk-2026-12-19-132, wq-181). The first recovery points become
eligible for deletion on 2027-01-22. Daily base backups already provide newer copies. postgres16 and
immich-pg each retain 7d.

The barman-cloud plugin ships barman 3.20.1 and applies `ObjectStore.spec.retentionPolicy` on its own
interval, independently of the PostgreSQL operand image. On the current MinIO, bulk deletion fails with
`MissingContentMD5` and barman successfully falls back to deleting individual files. The A3 dry run
passed with zero deletions under the 120d policy (`ops/changes.jsonl`, chg-2026-11-28-106).

`CNPGRetentionNotPruning` fires when the oldest recovery point exceeds the policy by more than two days
for six hours. Keep the thresholds in forge-pg's `prometheusrule.yaml` in sync with each ObjectStore.

## Disaster recovery

After the postgres16 switch a rebuild needs cert-manager, the operator and the plugin before the recovery Cluster.
`20-restore-postgres.sh` checks the plugin and applies the ExternalSecrets and ObjectStore itself, since its KS is
suspended (test: `hack/ci/test_dr_restore_postgres.py`).

`95-resume-backups.sh` uses `method: plugin` with `pluginConfiguration.name: barman-cloud.cloudnative-pg.io`.
