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
| 6 | MinIO buckets | Synology `/volume1/minio` | Check mirror coverage and freshness per repository in §C.1. Losing the NAS can destroy the only copy of in-house backups. |
| 7 | `VOLSYNC_REPO_PASSWORD` | 1Password `minio` item | Encryption password for the house restic repos. Forge, family-ai and mypka use separate passwords. If 1P + this password are both lost, even an intact MinIO bucket is unrecoverable. |
| 8 | MinIO IAM (forge identities `forge-pg`, `forge-volsync`) | MinIO `/data/.minio.sys/config/iam/` on the Synology export — **NOT in Git**; values in 1Password `minio-forge-pg` / `minio-forge-volsync` | Flux cannot restore it. After a MinIO rebuild from an empty volume, forge-pg barman and forgejo VolSync fail with AccessDenied until §A.4b is run. |
| 9 | Forge restic password | 1Password `minio-forge-volsync` → `RESTIC_PASSWORD` | **Separate from #7.** Encrypts only `s3://forge-volsync/forgejo`. Lost = the forge's git object backups are unrecoverable even with the bucket intact. |
| 10 | family-ai backup keys | Per-app IAM keys in SOPS set `volsync-family`. Restic password in 1Password `minio-family-ai-volsync` | `family-ai-volsync` holds open-webui, four Hermes profiles, gezinsdienst and three cloud state repositories. This bucket stays on the NAS and is excluded from off-site mirroring. |
| 11 | family-ai RAG model cache | PVC `family-ai/open-webui-models` - **NOT backed up by design** (reproducible). Only other copy: `~/family-ai-models` on the Mac Mini (HF cache layout, `SHA256SUMS` sha256 `e4d43631c08186772a7ebcd28829be55f8dcef6fa71f93aec046979de5f0a1b4`, 19 files) | Restore = re-copy `~/family-ai-models` into the new PVC (one-off pod + `kubectl cp`) OR re-download the pinned revisions (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2@e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1@1427fd652930e4ba29e8149678df786c240d8825`, same file subset), then `sha256sum -c SHA256SUMS` in the pod BEFORE Open WebUI mounts it. Without it Knowledge (RAG) fails; chat itself keeps working. |
| 12 | **MinIO container image** (`RELEASE.2024-09-09T16-59-28Z`, linux/amd64 `sha256:820c1d8460a7b494442049a40d05c975325db89b420f1369489ee01def3bb2b9`) | Offline OCI image layout on the Mac Mini: `~/Code/homelab-migration/backups/minio-image/minio-RELEASE.2024-09-09T16-59-28Z-linux-amd64-820c1d84.oci.tar` (sha256 `c3b9707f963bb3f44238ab0dd5fb573d3dff6c328dbc4706adebaae73a1ff830`, sums file next to it) + forge registry `forge.bluejungle.net/vdhict/minio` (private). Upstream quay.io/docker.io no longer serve it (MinIO archived, anonymous pulls 401; chg-2026-11-28-106). | Without it MinIO cannot start on a rebuilt cluster, so NO backup can be restored (every VolSync repo, both CNPG archives). Load it from the offline copy FIRST, see §A.3b. |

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
- The Synology NAS reachable at 172.16.2.246 with the existing MinIO data. Azure can restore only the mirrored prefixes listed in §C.1.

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

Order: MinIO image from the offline copy -> MinIO (NAS data) -> MinIO IAM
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

This suspends postgres16 and the distinct Flux Kustomizations, then pauses existing ReplicationSources, for all 48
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

### A.5a. Scoped VolSync credentials

For the initial expansion only, run these from the repo root on the Mini with
age decryption and the mypka-cluster service account available. Include both
updated encrypted storage Secrets in the same change before Flux reconciles.

```bash
hack/minio-iam/keys-volsync-home.sh extend
hack/minio-iam/keys-to-sops.sh volsync-family
hack/minio-iam/keys-mypka.sh create
```

The eleven new mypka sources must stay in the house. Before their first sync,
apply the `volsync-mypka` set below. Its `iam-apply.sh` step pre-creates
`mypka-volsync` as root. Each new user can list and modify only its own
`mypka-volsync/<app>/` prefix. Tenant movers use the S3 hostname on
envoy-internal. Keep `keukenbord` on `volsync/keukenbord`. See §C.1 for Azure coverage.

The first two commands add missing pairs to the existing SOPS sets. Keep the
encrypted files and their age key for DR. The original `minio-volsync-home`
item holds the original users only. The tenant command adds one 1Password
item per new source. Losing a tenant item's `RESTIC_PASSWORD` loses that
repository. For recovery, recover the original items and encrypted files
before provisioning IAM. Never create replacements for lost credentials.

Flux runs the home and family Jobs through `minio-iam-rest`. Verify that
`minio-iam-volsync-home` and `minio-iam-volsync-family` complete in storage.
For mypka, run the approved IAM change on the Mini with storage/MinIO
available. Only the IAM pairs are staged. The trap removes the temporary
Secret even if verification fails.

```bash
(
  set -e
  hack/minio-iam/keys-mypka.sh stage
  trap 'hack/minio-iam/keys-mypka.sh unstage' EXIT
  IAM_SET=volsync-mypka hack/minio-iam/run.sh apply /private/tmp/volsync-mypka-iam.log
)
```

Verify each ExternalSecret is Ready and each source has a successful sync.
Check for unreadable files and drill a restore before relying on the backups.
To roll back, revert the new sources and Jobs. Keep the keys and repositories
for restores. Never remove a whole IAM set to undo a single addition.

### A.6. Recover VolSync PVCs

Before restore-all, handle the manual claims below. The pause script
suspends their backup Kustomizations. Stop their writers separately.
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

Of 48 sources in [the restore inventory](../../hack/disaster-recovery/lib.sh), restore-all handles 30 claims.
This includes both Home Assistant claims under one Helm release and `gezinsdienst-data`.
The other 18 require manual recovery. Keep those sources paused until you have verified their data.
Suspending a backup-only Kustomization does not stop the writers in other deployments or repositories.

| Manual recovery | Procedure |
|---|---|
| `photos/immich-db` | Recover through CNPG. |
| `node-red-config`, `influxdb-influxdb2` | These retained claims have no workload. Recover to a new scratch claim and verify it. Leave the original intact and outside Flux ownership. The old `node-red` repository is separate. |
| `family-cloud-digest-state`, `hermes-cloud-spend-shared`, `hermes-profiel-cloud-spend-3` | Stop digest jobs and spend writers before recovery. Use CephFS RWX for the first two, block RWO for the third. Inspect spend snapshots in isolation. **Never roll back a live ledger** to an earlier total, which could allow the same budget to be spent twice. Reconcile current spending and digest delivery before restarting. |
| All 12 `mypka` sources | Coordinate with `cluster-wires` to stop writers. Use [the kitchen board proof](../../hack/ops/keukenbord-restore-proof.sh) as a reference only. Use each source’s own Secret, UID, labels, resources and snapshot class. Only keukenbord uses CephFS here. Keep the platform admission rules in place. |

For `keukenbord`, restore from `volsync/keukenbord`. For the other eleven, restore
from the local `mypka-volsync/<source>` repository. The source names are
`ortho`, `school`, `tennis`, `voetbal`, `travel-vdh`, `trip-autopilot`, `flight-checkin`,
`weerbutler`, `teamregie` (PVC `teamregie-state`), `mypka-runner` (PVC `mypka-runner-data`)
and `print3d-work`. Confirm each claim size with the tenant before provisioning a scratch claim.

For a manual recovery, use `restic-list.sh <source>` and the source’s own settings to populate a
ReplicationDestination with a fresh name and a manual trigger. Verify the selected snapshot ID and
mount a scratch PVC from the resulting snapshot read-only before deciding on a cutover.
Resume each suspended backup Kustomization separately when all claims it references are ready.

Restore-all resumes each automatically managed Kustomization once all its claims succeed. The first pass uses `DR_NO_RESUME=1` for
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

The standard house backups use **restic** (`components/volsync`, VolSync 0.13.1) to
`s3:http://minio.storage.svc.cluster.local:9000/volsync/<APP>`, password
`VOLSYNC_REPO_PASSWORD` from 1Password item `minio`. `components/volsync-restore`
was kopia until 2026-12-16 (VolSync 0.13 rejects `spec.kopia`); it is restic now
(8edc7427). It needs the `${APP}-volsync-secret` that `components/volsync`
creates, so add it NEXT TO `../volsync`. Forgejo, family-ai and mypka use their
own ExternalSecrets. See §A.6 for manual restores.

For a new drill use a fresh destination and PVC in the source namespace with
the app’s scoped repository Secret. Keep the original PVC in place. Use the
source’s mover settings and a manual trigger. Check `lastManualSync`,
`latestImage.name` and `latestMoverStatus.result`. Once the scratch PVC is
Bound, mount it read-only and compare counts, total size and newest mtime.
Remove only the drill resources after checking the result.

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

### C.1. MinIO mirror coverage

The [off-site mirror CronJob](../../kubernetes/main/apps/storage/minio-offsite-mirror/app/cronjob.yaml)
copies only **`cnpg-backups` and `volsync` to Azure each night**. It skips the
`immich-db` and `immich-pg` prefixes. The mirrored `volsync` repositories include
`keukenbord`, `home-assistant-homedir`, `node-red-config` and `influxdb-influxdb2`.
Check the last successful run and the target repository before relying on it.
A sync can propagate deletions.

**In-house only** — `mypka-volsync`, `family-ai-volsync`, `forge-volsync`,
`forge-backups` and `immich-backups` have no Azure copy. Keep them out of the
mirror loop and its `offsite-mirror-ro` policy. Never mirror the whole MinIO
share off-site. If the NAS is lost, the local backups may be lost with it.
Recreating a bucket and its IAM users does not restore snapshots.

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
