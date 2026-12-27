# Disaster Recovery Runbook

**Audience**: future-you, possibly under stress, possibly without your laptop.
**Goal**: rebuild the homelab cluster with all data restored, in <2 hours of hands-on time, from a worst-case starting point (all hardware lost, only offsite backups remain).

This runbook is intentionally **prescriptive**. Where automation exists, the script paths are listed. Where steps are manual, exact commands are given.

---

## TL;DR — recovery decision tree

```
What was lost?
├── A single PVC (e.g. zwave-js-ui store corrupted)
│   └── See: §B.1 — single VolSync app restore
├── Postgres data corrupted but cluster healthy
│   └── See: §B.2 — postgres point-in-time recovery
├── A whole node (e.g. one NUC died)
│   └── See: §B.3 — replace one node
└── EVERYTHING (cluster lost, all hardware gone)
    └── See: §A — full disaster recovery
```

---

## Critical assets — verify these survive any disaster

| # | Asset | Lives at | Lost = ? |
|---|---|---|---|
| 1 | Git repo | github.com/vdhict/vdhinfra | Recover from local clone OR re-init from any past clone |
| 2 | **Age private key** | `~/Code/homelab-migration/config/age.key` (184 B) | **CATASTROPHIC** — cannot decrypt any sops-encrypted state in repo, including the Talos secret bundle. **Back this up offline** (USB drive in a safe, printed QR, etc). |
| 3 | Talos secret bundle | `kubernetes/main/talos/talsecret.sops.yaml` (encrypted with #2) | Recoverable from git as long as #2 survives |
| 4 | Flux bootstrap age secret | `kubernetes/main/bootstrap/sops-age.sops.yaml` (encrypted with #2) | Same as #3 |
| 5 | 1Password vault | 1Password cloud | If 1Password account is lost, all runtime credentials are gone. 1Password keeps its own offsite versioning; recovery requires the 1P emergency kit. |
| 6 | MinIO buckets | Synology `/volume1/minio` (`cnpg-backups`, `volsync`) | **Single point of failure** — if the NAS dies, all backups die with it. See §C — gap analysis. |
| 7 | `VOLSYNC_REPO_PASSWORD` | 1Password `minio` item | Encryption password for every restic repo. If 1P + this password are both lost, even an intact MinIO bucket is unrecoverable. |
| 8 | MinIO IAM (forge identities `forge-pg`, `forge-volsync`) | MinIO `/data/.minio.sys/config/iam/` on the Synology export — **NOT in Git**; values in 1Password `minio-forge-pg` / `minio-forge-volsync` | Flux cannot restore it. After a MinIO rebuild from an empty volume, forge-pg barman and forgejo VolSync fail with AccessDenied until §A.4b is run. |
| 9 | Forge restic password | 1Password `minio-forge-volsync` → `RESTIC_PASSWORD` | **Separate from #7.** Encrypts only `s3://forge-volsync/forgejo`. Lost = the forge's git object backups are unrecoverable even with the bucket intact. |
| 10 | family-ai MinIO IAM + restic password (`family-ai-volsync`) | MinIO IAM on the Synology export (NOT in Git; `IAM_SET=family-ai hack/minio-iam/run.sh apply`); values in 1Password `minio-family-ai-volsync` (`ACCESS_KEY`, `SECRET_KEY`, `RESTIC_PASSWORD`) | Same as #8/#9 for `s3://family-ai-volsync/` (open-webui + three Hermes profiles). Lost `RESTIC_PASSWORD` = those backups unrecoverable. |
| 11 | family-ai RAG model cache | PVC `family-ai/open-webui-models` - **NOT backed up by design** (reproducible). Only other copy: `~/family-ai-models` on the Mac Mini (HF cache layout, `SHA256SUMS` sha256 `e4d43631c08186772a7ebcd28829be55f8dcef6fa71f93aec046979de5f0a1b4`, 19 files) | Restore = re-copy `~/family-ai-models` into the new PVC (one-off pod + `kubectl cp`) OR re-download the pinned revisions (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2@e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1@1427fd652930e4ba29e8149678df786c240d8825`, same file subset), then `sha256sum -c SHA256SUMS` in the pod BEFORE Open WebUI mounts it. Without it Knowledge (RAG) fails; chat itself keeps working. |
| 12 | **MinIO container image** (`RELEASE.2024-09-09T16-59-28Z`, linux/amd64 `sha256:820c1d8460a7b494442049a40d05c975325db89b420f1369489ee01def3bb2b9`) | Offline OCI image layout on the Mac Mini: `~/Code/homelab-migration/backups/minio-image/minio-RELEASE.2024-09-09T16-59-28Z-linux-amd64-820c1d84.oci.tar` (sha256 `c3b9707f963bb3f44238ab0dd5fb573d3dff6c328dbc4706adebaae73a1ff830`, sums file next to it) + forge registry `forge.bluejungle.net/vdhict/minio` (private). Upstream quay.io/docker.io no longer serve it (MinIO archived, anonymous pulls 401; chg-2026-11-28-106). | Without it MinIO cannot start on a rebuilt cluster, so NO backup can be restored (every VolSync repo, both CNPG archives). Load it from the offline copy FIRST, see §A.3b. |
| 13 | **MinIO static KMS key** (SSE-S3, G1 row a) | 1Password vault `home-infra-kms`, item `minio-kms-static`, field `MINIO_KMS_SECRET_KEY` (`forge-kms:<base64 of 32 bytes>`), PLUS an independent OFFLINE copy held by Sander (hash-compared, `hack/forge-sse/sander-kms-key.sh --verify-offline`) | **Lost key = every SSE-encrypted object (the forge-pg chain `forge-backups/forge-pg/forge-pg-enc1`) AND MinIO's encrypted IAM are unreadable, for good.** It can never be changed or removed once MinIO has written with it. In a rebuild the key must exist as Secret `storage/minio-kms` BEFORE MinIO starts (otherwise MinIO cannot read its own IAM). |

**Action item**: Make sure item #2 is on at least one offline medium. The literal contents:
```
$ cat ~/Code/homelab-migration/config/age.key
# AGE-SECRET-KEY-1...
```
Print it, scan it, store it. It is 184 bytes — fits on a sticky note.

---

## §A — Full disaster recovery (cluster + hardware lost)

**Prerequisites you must have on hand:**
- A laptop with `sops`, `age`, `talosctl`, `kubectl`, `helmfile`, `flux`, `just`, `git` installed (mise can install all of these from the repo's `.mise.toml`)
- The age private key from item #2 above
- 1Password access (for runtime secrets)
- 6 nodes (3 control plane + 3 worker) booted from the Talos ISO at `https://factory.talos.dev/image/4b3cd373a192c8469e859b7a0cfbed3ecc3577c4a2d346a37b0aeff9cd17cdb0/v1.12.6/metal-amd64.iso`
- The Synology NAS reachable at 172.16.2.246 with the existing MinIO data (or restored from offsite mirror — see §C)

### A.1. Clone the repo and restore the age key

```bash
git clone git@github.com:vdhict/vdhinfra.git
cd vdhinfra

# Place the age key where sops + Flux expect it
mkdir -p ~/Code/homelab-migration/config
# Restore the key from offline backup
cp /path/to/offline/age.key ~/Code/homelab-migration/config/age.key
chmod 600 ~/Code/homelab-migration/config/age.key
export SOPS_AGE_KEY_FILE=~/Code/homelab-migration/config/age.key

# Verify decryption works
sops -d kubernetes/main/cluster/cluster-secrets.sops.yaml | head -5
# Expected: plaintext SECRET_DOMAIN, SECRET_ACME_EMAIL, etc.
```

**If the sops decryption fails**, STOP. The age key is wrong or corrupted. Recovery is not possible without it.

### A.2. Install tools

```bash
mise install
```

This installs the exact pinned versions of every tool from `.mise.toml`.

### A.3. Apply Talos config and bootstrap Kubernetes

```bash
just main bootstrap
```

This single command (defined in `kubernetes/main/bootstrap/mod.just`) does:

1. `talos`: applies Talos config to all 6 nodes from `kubernetes/main/talos/clusterconfig/`
2. `kubernetes`: bootstraps the K8s control plane via `talosctl bootstrap`
3. `kubeconfig`: fetches the kubeconfig
4. `wait`: waits for all nodes Ready
5. `namespaces`: creates all app namespaces
6. `secrets`: applies the sops-age secret (decrypted with item #2)
7. `resources`: applies `bootstrap/resources.yaml` (CRDs needed early)
8. `crds`: helmfile-templates and applies `00-crds.yaml`
9. `apps`: helmfile-syncs `01-apps.yaml` (cilium, coredns, spegel, cert-manager, flux-operator, flux-instance, onepassword-connect)

After this completes, **Flux is running and reconciling from git**. Within minutes, it will start applying every app — including stateful ones with empty PVCs. This is the point where data recovery must begin.

### A.3b. MinIO image: load from the offline OCI copy, BEFORE the forge

Rebuild order matters (chg-2026-11-28-106, Argus B6). The forge restores from
MinIO (forge-pg barman `s3://forge-backups`, forgejo VolSync `s3://forge-volsync`),
and once MinIO's HelmRelease points at the forge mirror
(`forge.bluejungle.net/vdhict/minio@sha256:820c1d84...`) MinIO pulls its image
FROM the forge. With Ceph lost that is a deadlock. Upstream (quay.io, docker.io)
no longer serves the image at all, and the Spegel node cache dies with the nodes.

After the Silo switch use the matching Silo image for the data volume. The following
MinIO 2024 image commands apply only to the pre-switch deployment. Restore the original
key as field `MINIO_KMS_SECRET_KEY` and mount it at `/kms/MINIO_KMS_SECRET_KEY`
via `MINIO_KMS_SECRET_KEY_FILE`. Verify the offline hash before startup. Never generate a replacement.

Order: MinIO image from the offline copy -> KMS key Secret `storage/minio-kms` (asset #13, from 1Password
`home-infra-kms` or the offline copy) -> MinIO (NAS data) -> MinIO IAM
(§A.4b) -> forge-pg + forgejo restore -> forge registry -> everything else.

```bash
cd ~/Code/homelab-migration/backups/minio-image
shasum -a 256 -c minio-RELEASE.2024-09-09T16-59-28Z-linux-amd64-820c1d84.oci.tar.sha256
tar -xf minio-RELEASE.2024-09-09T16-59-28Z-linux-amd64-820c1d84.oci.tar
# Push the layout unchanged to any registry the new cluster can reach (a
# temporary one is fine), keep the DIGEST, then point MinIO's HelmRelease at
# <registry>/minio@sha256:820c1d8460a7b494442049a40d05c975325db89b420f1369489ee01def3bb2b9
crane push minio-RELEASE.2024-09-09T16-59-28Z-linux-amd64-820c1d84 <registry>/minio:RELEASE.2024-09-09T16-59-28Z-linux-amd64
crane digest <registry>/minio:RELEASE.2024-09-09T16-59-28Z-linux-amd64   # must print sha256:820c1d84...
```

The layout holds only the linux/amd64 manifest of upstream index
`sha256:1ca1b68b...` (the node cache held no other platform; the index itself is
kept as `source-index-quay-minio-1ca1b68b.json`). Unmodified upstream, AGPLv3,
source github.com/minio/minio tag RELEASE.2024-09-09T16-59-28Z.

### A.4. **CRITICAL — Pause stateful apps before they start with empty data**

Run **immediately** after step A.3 (literally seconds matter — stateful apps may already be reconciling):

```bash
hack/disaster-recovery/15-pause-stateful.sh
```

This suspends postgres16 and the distinct Flux Kustomizations, then pauses existing ReplicationSources, for all 19
VolSync sources, including immich-db. Check warnings for missing Kustomizations
and rerun after they appear. The script saves positive replica counts before scaling to zero.
Keep `DR_STATE_DIR` (default `$HOME/.local/state/vdhinfra-dr`) across retries.

### A.4b. Re-create MinIO IAM (forge identities)

MinIO keeps users and policies on its own `/data` backend, not in Kubernetes,
so Flux does not bring them back. Since chg-2026-09-23-002 the forge does not
use MinIO root: `devtools/forge-pg` authenticates as `forge-pg` (policy
`forge-backups-rw`, bucket `forge-backups` only) and `devtools/forgejo`'s
VolSync as `forge-volsync` (policy `forge-volsync-rw`, bucket `forge-volsync`
only). Every other consumer still uses root and is unaffected.

`hack/disaster-recovery/00-prereqs.sh` runs this check and offers to fix it.
By hand:

```bash
hack/minio-iam/run.sh check        # read-only; exit 3 = identities missing
hack/minio-iam/run.sh apply /tmp/minio-iam-dr.txt   # idempotent; safe to re-run
```

`apply` needs the 1Password items `minio-forge-pg` (ACCESS_KEY, SECRET_KEY) and
`minio-forge-volsync` (ACCESS_KEY, SECRET_KEY, RESTIC_PASSWORD) in vault
`home-infra`. It pre-creates both buckets with root, creates both policies and
users, then proves each identity: positive put/get/list/delete in its own
bucket, and HTTP 403 on list/get/put/delete in every other bucket plus
`mc admin`. The evidence file holds that proof. No secret is printed.

- If MinIO came back from the NAS with `/data/.minio.sys` intact, the
  identities survived and `check` passes. Nothing to do.
- If `check` fails with the 1Password items gone too: generate new keys (40
  chars, alphanumeric), store them in new items with the same names, run
  `apply`, then force-sync `devtools/forge-pg-backup` and
  `devtools/forgejo-volsync`. A NEW `RESTIC_PASSWORD` cannot open the existing
  `forge-volsync/forgejo` repo (see asset #9).
- Rollback: `hack/minio-iam/run.sh remove <evidence>` removes both users and
  policies. It never deletes a non-empty bucket. `remove` still needs the two
  1Password items (it reuses the same ExternalSecret); if they are gone, do it
  by hand as root from any mc pod: `mc admin user remove <alias> forge-pg`,
  `... forge-volsync`, `mc admin policy remove <alias> forge-backups-rw`,
  `... forge-volsync-rw`.

> **forge-pg is not in the DR scripts.** The forgejo volume is (VolSync), its
> database is not: `20-restore-postgres.sh` covers postgres16 only. Suspend
> `forge-pg` by hand at step A.4 (`flux -n flux-system suspend ks forge-pg`). A
> fresh `forge-pg` pointed at a bucket that already holds WAL will refuse to
> archive, by design (barman-cloud-check-wal-archive).

#### Forge-pg plugin recovery

Install the barman-cloud plugin and create ObjectStore `forge-pg` in the recovery
namespace from `kubernetes/main/apps/devtools/forge-pg/app/objectstore.yaml`.
Keep `s3://forge-backups/forge-pg` and supply the scoped backup credentials there.
For a drill use read-only credentials. Keep the writer suspended during a production restore.
Use the following fragment in the recovery Cluster in place of initdb.

```yaml
spec:
  bootstrap:
    recovery:
      source: forge-pg-source
  externalClusters:
    - name: forge-pg-source
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: forge-pg
          serverName: forge-pg-enc1
```

For the old plaintext chain set `serverName: forge-pg` instead. Select a base backup and
WAL target within the same chain. Check the selected server's ObjectStore
`status.serverRecoveryWindow` and available backups before choosing a target.
The old chain stops at cutover. For the new chain use a target after its first successful
base backup. Silo decrypts reads with asset #13. Keep the key out of the database pods.
Before resuming archiving, configure a fresh writer server name to avoid reusing the restore source.

### A.5. Recover postgres from barman

```bash
hack/disaster-recovery/20-restore-postgres.sh
```

This:
1. Verifies MinIO is reachable and `cnpg-backups/postgres16` contains a base backup
2. Generates a one-shot recovery cluster manifest from `recovery-templates/postgres16-recovery.yaml`
3. Deletes any existing (empty) postgres16 cluster
4. Applies the recovery manifest — CNPG bootstraps from barman, replays WAL to the latest point
5. Waits for the recovery to complete
6. Re-resumes the postgres16 Flux KS — which then applies the canonical (non-recovery) cluster spec via `cnpg.io/skipReinitWithMode` annotation (or similar — see script comments)

Recovery time: **~5–10 minutes** for current ~300 MiB of data. WAL replay adds time proportional to how much WAL has accumulated since the last base backup.

### A.6. Recover VolSync PVCs

Inspect all snapshots per app. Choose a common cutoff before data loss and
any empty rebuild backups. Use a past RFC3339 timestamp
with Z or a numeric offset such as +02:00. Replace the example below.
On a fresh cluster without saved sizes, check the sizes in `lib.sh` before
opting in with `DR_USE_TABLE_SIZE=1`.

```bash
hack/disaster-recovery/restic-list.sh zwave-js-ui
export DR_RESTORE_AS_OF='2025-01-02T03:04:05Z'
DR_USE_TABLE_SIZE=1 hack/disaster-recovery/30-restore-volsync-all.sh
```

Restore-all handles 18 claims, starting with home automation. It skips
`photos/immich-db`. Recover that database manually through CNPG and resume
its Kustomization separately. Each other Kustomization resumes once at the
end if all its claims succeeded. The first pass uses `DR_NO_RESUME=1` for
volumes only. The second finishes each workload and unpauses its source
after rollout. Check restored data as described in §B.1a.

### A.7. Verify everything

```bash
hack/disaster-recovery/90-verify.sh
```

Check cluster health and PVC binding. Verify file contents separately.

### A.8. Trigger backups

Check backup schedules separately. This script triggers a postgres16 backup
and unpauses sources with marked claims; VolSync then runs on its schedule.
It fails, with names, while any source is paused, missing or on a manual trigger. For other sources
it prints a command to run after verification. Use `DR_UNPAUSE_ALL=1`
only after verifying all claims, including manual recoveries.

```bash
hack/disaster-recovery/95-resume-backups.sh
```

After this, the next scheduled CNPG ScheduledBackup + VolSync hourly sync will create a new restore point. **Wait for at least one full backup cycle to complete before declaring recovery done.**

---

## §B — Partial recovery scenarios

### §B.1. Single VolSync app restore

Scenario: just one PVC is corrupted (e.g. zwave store got nuked by a bad upgrade).

Order matters. While the Kustomization runs, Flux reverts a pause made with
plain `kubectl`, and the source may back up the damaged volume again. So:

1. Suspend the Kustomization (`ks` column in `lib.sh`; the Hermes profiles share
   `family-ai-hermes`).
2. Pause the source.
3. Choose a cutoff as in A.6.
4. Restore. The script resumes the Kustomization and unpauses the source.

```bash
flux suspend ks zwave-js-ui
kubectl -n home-automation patch replicationsource zwave-js-ui --type merge -p '{"spec":{"paused":true}}'
hack/disaster-recovery/restic-list.sh zwave-js-ui
DR_RESTORE_AS_OF='2025-01-02T03:04:05Z' hack/disaster-recovery/30-restore-volsync-app.sh zwave-js-ui
```

If you stop halfway, `flux resume ks <ks>` and unpause the source yourself.
An app with a suspended HelmRelease, or with 0 replicas that no script
remembered, gets its volume back and stays off. A second restore with another
cutoff is refused unless `DR_REPLACE_RESTORED=1`.

`DR_DRY_RUN=1` previews without writes. The script pauses the source and
saves the live PVC request before replacement. An absent claim needs a
saved size or explicit table opt-in. The new claim carries
`dr.vdhinfra/restored` with the cutoff. Rerun without a cutoff to finish
binding, cleanup, Flux resume, scaling and rollout. Even `FORCE=1` preserves
marked claims. Only `DR_REPLACE_RESTORED=1` allows another replacement.
A missing Hermes sibling leaves Flux suspended. Verify data before step 95.

### §B.1a. Tested restic restore procedure (drill 2026-12-16, chg-2026-12-16-017)

All VolSync backups are **restic** (`components/volsync`, VolSync 0.13.1) to
`s3:http://minio.storage.svc.cluster.local:9000/volsync/<APP>`, password
`VOLSYNC_REPO_PASSWORD` from 1Password item `minio`. `components/volsync-restore`
was kopia until 2026-12-16 (VolSync 0.13 rejects `spec.kopia`); it is restic now
(8edc7427). It needs the `${APP}-volsync-secret` that `components/volsync`
creates, so add it NEXT TO `../volsync`. forgejo and the family-ai apps use their
own Secrets/buckets and are NOT covered by this component.

Tested sequence (non-destructive drill into a scratch namespace; for a real
restore use the app namespace and the app's PVC name after suspend + scale 0 +
PVC delete, see the component header):

```bash
# 1. Render ExternalSecret + RD + PVC from the components for one app
export APP=esphome VOLSYNC_CLAIM=esphome-config-drill   # real restore: the app's claim
# S3 key for the ExternalSecret; set it, the component's defaults are not to be relied on.
# Drill: root, because the per-app key stores do not admit the scratch namespace.
# Real restore in the app namespace: use the app's own VOLSYNC_S3_STORE, _ITEM,
# _AK_FIELD and _SK_FIELD from its install.yaml instead.
export VOLSYNC_S3_ITEM=minio VOLSYNC_S3_AK_FIELD=MINIO_ROOT_USER VOLSYNC_S3_SK_FIELD=MINIO_ROOT_PASSWORD
for f in kubernetes/main/components/volsync/secrets.yaml \
         kubernetes/main/components/volsync-restore/replicationdestination.yaml \
         kubernetes/main/components/volsync-restore/pvc.yaml; do
  flux envsubst < "$f" | yq '.metadata.namespace = "volsync-drill"'; echo '---'
done > restore.yaml
kubectl create ns volsync-drill && kubectl apply -f restore.yaml
# 2. Wait for the restore (trigger manual: restore-once runs on create)
kubectl -n volsync-drill get replicationdestination esphome-dst \
  -o jsonpath='{.status.lastManualSync} {.status.latestImage.name} {.status.latestMoverStatus.result}'
# 3. PVC (dataSourceRef -> RD) goes Bound; mount it read-only in a busybox pod and
#    count only: files, dirs, du -sk, newest mtime. Compare with the source PVC.
# 4. Drill only: kubectl delete ns volsync-drill, then read back NotFound for the
#    ns, its Secret, the VolumeSnapshotContent and the PV (class deletionPolicy Delete).
```

> **WARNING (Argus M1):** the restic mover runs `restic init` when the repo does
> not exist. A wrong `APP` or repository URL therefore creates a NEW empty repo
> and reports a **Successful** empty restore. Before a restore, check the
> ReplicationSource for that app has a recent `Successful` sync; after it, the
> mover log must name a snapshot ID (`restoring snapshot <id>`) and the restored
> PVC must have **file count > 0** matching the source. 0 files = failed restore.

Drill result 2026-12-16 10:17Z: esphome snapshot 708bc6ba (backup 10:00:20Z)
restored in 18 s; restored PVC files=34, newest mtime equal to the source PVC
(34 files on the PVC; `/config/.esphome` is an emptyDir cache, not backed up).
Namespace, Secret, snapshot content and PV read back NotFound afterwards.

The revised scripts render mover settings from Git with Flux and yq v4.
They were tested with mocks only and have not run against a cluster.
The drill above tested the component procedure.

### §B.2. Postgres point-in-time recovery (PITR)

Scenario: a bad migration corrupted the `home_assistant` database 2 hours ago.

```bash
hack/disaster-recovery/20-restore-postgres.sh --pitr "2026-04-07 14:00:00+02"
```

This is the same script as §A.5 but with a `--pitr` flag that adds `recoveryTarget.targetTime` to the recovery manifest. CNPG replays WAL up to that timestamp instead of the latest available.

You can also use `--pitr-backup-id <id>` to recover to a specific base backup (useful if you know exactly which backup is the last clean one).

### §B.3. Replace one node

Scenario: one of your NUCs died. The cluster keeps running on the remaining 5 nodes; this is just adding a replacement back.

This is **not a data recovery scenario** — Ceph re-replicates automatically once the new node joins. Steps:

```bash
# 1. Boot the new node from the Talos ISO at the same MAC address
# 2. Apply the existing Talos config for that hostname
just main talos apply-node vdhclu01node03

# 3. Wait for the node to join and Ceph to rebalance
kubectl wait node vdhclu01node03 --for=condition=Ready --timeout=10m
just main sync-hr rook-ceph rook-ceph-cluster
```

If the new node has a different MAC, update `kubernetes/main/talos/talconfig.yaml` first.

**NFS:** add a new worker's IP to the minio and cluster NFS rules first (DSM API, see CMDB `storage.nas.nfs`). Since 2026-12-04 those exports admit only 172.16.2.81, .82 and .83; a worker with any other IP cannot mount MinIO's backup store or scrypted's data, and a hard NFS mount hangs instead of failing.

---

## §C — Gap analysis (what's NOT yet covered)

### C.1. **MinIO offsite mirror — single point of failure**

Currently: `cnpg-backups` + `volsync` buckets exist only on the Synology NAS at `/volume1/minio`. If the NAS dies (disk failure, lightning strike, theft), **all backups die with it**.

Mitigation options, in order of operational simplicity:

**Option 1: Synology Hyper Backup (NAS-side)**
- Configure Hyper Backup task on the Synology
- Source: `/volume1/minio`
- Target: Backblaze B2, AWS S3, Azure, or another Synology
- Pros: zero cluster involvement, encryption at rest, NAS-native scheduling
- Cons: tied to Synology UI, no in-cluster visibility

**Option 2: In-cluster `mc mirror` CronJob**
- Add a CronJob in `storage` ns running `minio/mc:latest`
- Daily `mc mirror local/{cnpg-backups,volsync} remote/...`
- Credentials from a new 1P field (`MINIO_OFFSITE_*`)
- Pros: same secret-management pattern as everything else, observable from cluster-health
- Cons: additional cluster surface area, requires offsite credentials

**Option 3: rclone CronJob (more provider support)**
- Same as option 2 but with rclone for non-S3 targets (Google Drive, OneDrive, Dropbox, etc.)
- Useful if you want to put backups in a personal cloud you already have

**Recommendation**: Option 1 (Synology Hyper Backup → Backblaze B2) is the cheapest and least invasive. ~$0.005/GB/month at B2 — your ~600 MiB of backups would cost <$0.01/month. Configure once, forget.

**Until this is in place**, treat the Synology as a hot copy and **manually rsync `/volume1/minio` to a USB drive monthly**. Don't skip this.

### C.2. Age key not yet backed up offline

**Action item**: copy `~/Code/homelab-migration/config/age.key` to:
- A physical USB drive in a safe at home
- A second USB drive in a different physical location (parent's house, bank safety deposit box, etc.)
- Optionally: print as a QR code (it's only 184 bytes — fits in a small QR)

The key looks like `AGE-SECRET-KEY-1...` — once printed, it's recoverable by retyping.

### C.3. Talos schematic + boot ISO

The Talos boot ISO URL is in memory (`https://factory.talos.dev/image/4b3cd373.../v1.12.6/metal-amd64.iso`). If Talos's image factory ever disappears, recovery becomes harder.

**Mitigation**: download the ISO once and store it on the same offline medium as the age key. It's ~80 MiB.

### C.4. DR procedure not yet tested

Single-app VolSync restore drilled 2026-12-16 (§B.1a, esphome, OK). The full
cluster DR path is still unverified by drill. Recommended cadence:
- Quarterly: full DR drill into a test cluster (or Talos-in-Docker if hardware unavailable)
- Verifies the runbook still matches reality + your familiarity with the steps

---

## §D — Frequently missed pitfalls

1. **Don't forget to SUSPEND the Flux KS before deleting a PVC.** Without suspending, Flux will recreate the PVC empty within seconds, and the volsync-restore component won't get a chance to populate it.

2. **The CNPG recovery manifest is one-shot.** Once postgres has been recovered, you must remove the `bootstrap.recovery` block and re-apply the canonical cluster manifest, or every pod restart will trigger another recovery attempt.

3. **VolSync ReplicationDestination uses the same encryption password as ReplicationSource.** If `VOLSYNC_REPO_PASSWORD` was rotated but the rotation didn't get into the restored 1P, restore will fail with `cipher: message authentication failed`.

4. **Don't restore from a backup taken WHILE you were already in a degraded state.** If postgres started crashing 6 hours ago and the backup ran 4 hours ago, that backup is corrupt-state. Use `--pitr` to recover to a moment BEFORE the corruption began.

5. **The cluster-secrets Secret is bootstrapped via helmfile, not Flux.** A re-bootstrap re-creates it from `bootstrap/cluster-secrets.sops.yaml` (decrypted with the age key). It is intentionally NOT in the Flux kustomization — see commit `173c8ba` for the reasoning.
6. **New or renumbered worker IPs: add a new worker's IP to the minio and cluster NFS rules first.** Those NAS exports admit only 172.16.2.81-.83 (CMDB `storage.nas.nfs`). A rebuild on new IPs otherwise loses access to the MinIO backup store, so every restore from MinIO stalls.

---

## §E — Useful one-liners during recovery

```bash
# Find the most recent postgres barman base backup ID
mc ls local/cnpg-backups/postgres16/postgres16/base/ | sort | tail -5

# List all restic snapshots for a VolSync app
hack/disaster-recovery/restic-list.sh zwave-js-ui

# Force a fresh manual sync trigger on a ReplicationSource. Remove trigger.manual
# afterwards: while it is set, VolSync ignores the schedule.
kubectl -n home-automation patch replicationsource zwave-js-ui --type merge \
  -p '{"spec":{"trigger":{"manual":"force-'$(date -u +%s)'"}}}'

# Suspend / resume a Flux KS
flux suspend ks postgres16
flux resume ks postgres16

# Show cluster bootstrap progress (during step A.3)
kubectl get nodes -w
```

---

## See also

- `kubernetes/main/bootstrap/mod.just` — the `just main bootstrap` recipe
- `hack/disaster-recovery/` — recovery automation scripts
- `hack/disaster-recovery/recovery-templates/` — manifest templates
- `docs/ai-context/WORKFLOWS.md` — day-to-day operational workflows
