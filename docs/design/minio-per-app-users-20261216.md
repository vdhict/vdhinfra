# MinIO per-app users and root rotation (design, 2026-12-16)

Incident: inc-2026-09-20-002 (now also holds inc-2026-12-16-075). Finding: Argus H1 on chg-2026-12-16-017.
Reviewed: Argus GO-with-conditions (`argus-review-minio-per-app-users-2c5a4478-20261216T114928Z`), conditions
A1-A2 and B1-B7 are folded in below. On main: step 0 (audit), the IAM tooling, policies, sets and the
no-op component change. Still on the unpushed branch `heph/minio-per-app-users`: the per-app switches, the
CNPG/mirror/Mini ExternalSecrets and the `00-prereqs.sh` loop (pushed together with step 6, Argus A1).
No MinIO user, key, 1Password item or root change exists yet. Every step that creates a credential is marked
**[CRED]** and waits for Sander's own yes.

## 1. Measured root consumers (2026-12-16, read-only)

Method: every Opaque Secret in the cluster whose access-key field hashes (sha256, 8 chars) to the same
value as `storage/minio-secret` `MINIO_ROOT_USER`. No value was printed. Cross-checked against the
ExternalSecrets that reference the 1Password item `minio`, and against the Mac Mini's own scripts.

| # | Consumer | Secret (ns/name) | Live use (measured) |
|---|---|---|---|
| 1-12 | VolSync: esphome, home-assistant, mealie, node-red, zigbee2mqtt, zwave-js-ui (home-automation); plex, radarr (media); dispatcharr; jellyfin; ntfy; vikunja | `<ns>/<app>-volsync-secret` | Every RS `lastSync` Successful 10:40-11:35Z today; mover pods in Loki over 48 h in every namespace |
| 13 | CNPG postgres16 barman | `database/cnpg-backup-secret` | 2071 barman/WAL log lines in 48 h |
| 14 | Offsite mirror (rclone) | `storage/minio-offsite-mirror-secret` | Daily job, last 2026-12-16 04:30 Complete (about 4.3 GiB checked) |
| 15 | **Mac Mini `~/bin/claude-backup`** (launchd, 03:00) | reads `storage/minio-secret` itself through the API with the admin client cert | Ran 14, 15 and 16 Dec; PUT plus its own DELETE-prune in `mac-mini-backups` through LB 172.16.2.245 |
| - | MinIO itself | `storage/minio-secret` | server |
| - | `hack/minio-iam` Jobs, DR `00-prereqs.sh`, `20-restore-postgres.sh` | read `storage/minio-secret` on demand | operator/DR only; they stay on root on purpose |

These already use scoped users: forgejo (`forge-volsync`), forge-pg (`forge-pg`), open-webui and the 3 Hermes
profiles (`family-ai-volsync`). So the root consumers are 12 VolSync apps, not 17.

What could not be measured:
- **Per access key live traffic.** MinIO has no audit log configured, and Hubble's relay buffer holds about 15 s
  (15 flows to :9000). Requests grouped by access key are therefore not available today. Step 0 adds this.
- The `thanos` bucket. No Secret maps root for it, and nothing in the repo points at it. Step 0 will show whether
  anything touches it.
- Side finding: the header of `claude-backup` says the mirror copies `mac-mini-backups` to Azure. It does not. The
  loop is `cnpg-backups volsync` only, so the Mini backup has no offsite copy.

## 2. Azure offsite (Larry's question 3)

- **Declared (Bicep, `infrastructure/azure/main.bicep`):**
  - blob soft delete on, 14 days;
  - container soft delete on, 14 days;
  - versioning **off**;
  - lifecycle: archive after 90 d, delete after 365 d.
- **Live: NOT verified.** `az` on the Mini is signed in, but the refresh token expired after 90 days of inactivity
  (AADSTS700082). Read step for Sander, on the Mini:
  ```bash
  az login
  az storage account blob-service-properties show -n vdhinfrabackups -g rg-vdhinfra-backups \
    --query "{softDelete:deleteRetentionPolicy, containerSoftDelete:containerDeleteRetentionPolicy, versioning:isVersioningEnabled}" -o json
  ```
- **Mirror credential:** the storage account **shared key** (`AZURE_STORAGE_KEY`, `allowSharedKeyAccess: true`),
  not a SAS.
  - It has full data-plane rights, including delete.
  - It can also switch soft delete off itself (Set Blob Service Properties is a data-plane call), so soft delete
    does not protect against someone who holds this key.
  - `rclone sync` carries a deletion in MinIO to Azure on the next 04:30 run. Today the 14-day soft delete is the only
    net, and only if the deletion is noticed within 14 days.
- **Correction (Argus B1):** with MinIO versioning, an app key's delete writes a delete marker. `rclone sync` lists
  current versions only, so the object **is** deleted in Azure on the next 04:30 run. Azure soft delete (14 d, if
  live) is a second, shorter net. The real protection is the **non-current version in MinIO**, which the app key
  cannot read, list or delete.
- **Proposal:**
  - **Free, in this plan (step 10):** MinIO bucket versioning plus ILM on `volsync`, `cnpg-backups` and
    `mac-mini-backups`, with non-current versions kept **30 days**:
    `mc ilm rule add --noncurrent-expire-days 30 --expire-delete-marker`.
    - Only root can purge history.
    - MinIO runs `xl-single` (measured), which supports versioning.
    - The cost is NAS space for 30 days of non-current versions. Measure bucket sizes before and 7 days after.
  - **Free, a separate [CRED], after Sander's `az login` read:** a container SAS `racwdl` issued against a
    **stored access policy** (revocable by deleting the policy), expiry ≤ 1 year.
    - rclone needs delete for `sync`, so the window is soft delete 14 d (Azure) plus 30 d non-current (MinIO).
    - The SAS cannot change service properties.
    - Afterwards set `allowSharedKeyAccess: false`, but only after checking that nothing else uses the account
      key.
  - **Costs money, not in this plan:** Azure versioning or immutability, or `rclone copy` without delete. Storage
    grows by about 4 GiB a day before lifecycle deletes it. Larry gets the amount first, once the live size is
    read.

## 3. Design

### Identities and policies (`hack/minio-iam/sets/gen.py` renders them; static files committed)

| Access key | Policy | Scope |
|---|---|---|
| `volsync-<app>` ×12 | `volsync-<app>-rw` | `ListBucket` on `volsync` only with `s3:prefix` = `<app>/*`; Get/Put/Delete/multipart on `volsync/<app>/*` |
| `cnpg-postgres16` | `cnpg-postgres16-rw` | same shape on `cnpg-backups/postgres16/*` |
| `offsite-mirror-ro` | `offsite-mirror-ro` | `ListBucket` + `GetObject` on `cnpg-backups` and `volsync`; no write, no delete |
| `mac-mini-backup` | `mac-mini-backups-rw` | bucket `mac-mini-backups` RW (the script prunes its own tarballs) |

**Delete is required:**
- restic deletes its `locks/` object on every run;
- `forget`/`prune` run because the component sets `retain` (24 h / 7 d) with `pruneIntervalDays: 7`, and the
  family-ai sets use 1;
- barman retention is `7d`.

The answer to "a per-app key can still wipe its own backups" is therefore not "no delete". It is versioning
(step 10) plus the prefix scope, so the damage stays inside one app.

Never granted: `DeleteObjectVersion`, `GetObjectVersion`, `ListBucketVersions`, bucket versioning, lifecycle or
policy calls, `CreateBucket`, admin. After step 10 this is **proven, not assumed**:
`VERSIONED=1 IAM_SET=<set> run.sh apply` re-runs the sets with tests V1-V7 (Argus B2). Each of these must return
403: delete by versionId, get by versionId, list versions, versioning suspend, ILM put and bucket policy put.

**Open point for the Jobs (Argus B3): HeadBucket.**
- MinIO authorises HeadBucket as `s3:ListBucket` without an `s3:prefix`, so the prefix condition may deny it.
- barman's connectivity test and `restic init` both call it. Hourly restic runs on an existing repo do not.
- The sets prove it before any workload switches:
  - `restic-check` runs R2-init;
  - `backup-infra` runs `barman-check.sh` (`barman-cloud-backup-list` from the CNPG operand image, read-only).
- **If either fails:** policy variant B. Allow `s3:ListBucket` on the bucket **without** a condition, and keep
  Get/Put/Delete on `<bucket>/<prefix>/*`.
  - It reveals other apps' object **names**, which are restic content hashes and barman file names, but no
    contents.
  - It is a separate, reviewed commit to `gen.py`.

### How users get created (keys never printed)

1. **[CRED] 1Password items:** Sander runs `hack/minio-iam/keys-to-1password.sh <set>` on the Mini (op,
   Touch ID).
   - The 40-character alphanumeric key is generated in python (`secrets`) and goes python → `op item create`
     through stdin.
   - It never reaches argv, a file, the terminal or a model session.
   - The script refuses to overwrite an existing item.
   - This is the existing write route (the Connect token is read-only, chg-2026-10-13-005).
   - 1Password stays the source of truth that DR needs. MinIO IAM lives on the NAS, not in Git.
2. **[CRED] MinIO users:** `IAM_SET=<set> hack/minio-iam/run.sh apply <evidence>` is the existing one-shot
   pattern. It runs server-side dry-run → ExternalSecret → Job → evidence → delete everything.
   - Init `iam-apply` (the only container that holds root, key by key): creates the policy and user and attaches
     exactly one policy.
   - Init `restic-check`: VolSync's own restic 0.18 replays the mover's sequence under
     `volsync/<app>/_iam-verify/` with the scoped key only.
   - Main `verify`: positive checks on its own prefix, and **HTTP 403 on two other apps' prefixes**, on the
     bucket root, on every other bucket, on `mc admin` and on `mb`. That is the AccessDenied proof per app, and
     it runs before any workload switches.

Sets, in order: `volsync-canary` (esphome), `volsync-apps` (11), `backup-infra` (cnpg, mirror, Mini).

Each set has its own ClusterSecretStore, ServiceAccount and Role (tsk-2026-12-22-138).
The VolSync stores are `minio-keys` (apps), `minio-keys-canary` (canary), `minio-keys-family` (family-ai),
`minio-keys-photos` (photos) and `minio-keys-desktop` (desktop-vm). Only `minio-keys-cnpg` reads
`backup-infra` for the `database` namespace.

Merge vdhinfra PR 698 before the desktop store change. Its `hack/minio-iam/keys-desktop-vm.sh` supplies
the MinIO user and the Secret `minio-iam-keys-volsync-desktop` for `minio-keys-desktop`.

### Workload switch

- **`components/volsync/secrets.yaml`:** explicit `data` refs replace `dataFrom.extract: minio`, so the Azure key
  no longer passes through 12 ExternalSecrets.
  - Defaults select root, so the commit renders identical Secrets. This was checked with `flux envsubst`.
  - An app switches with three `postBuild.substitute` lines in its `install.yaml`: `VOLSYNC_S3_ITEM`,
    `VOLSYNC_S3_AK_FIELD`, `VOLSYNC_S3_SK_FIELD`. There is one commit per app.
- **Restore:** `components/volsync-restore` and `hack/disaster-recovery/30-restore-volsync-app.sh` use
  `${APP}-volsync-secret`, so a restore uses the scoped key automatically. No change is needed.
  - `00-prereqs.sh` now checks and re-creates all five IAM sets.
  - DR runbook asset #13 is added.
- **CNPG:** `cnpg-backup` ExternalSecret → `minio-cnpg-postgres16`.
- **Mirror:** `MINIO_ACCESS_KEY`/`MINIO_SECRET_KEY` come from `minio-offsite-mirror-ro`. Azure stays on the
  `minio` item.
- **Mini (Argus B5):** `storage/minio-mac-mini-backup` (ExternalSecret).
  - Today `~/bin/claude-backup` writes the cluster-admin client cert and key to a temp dir and calls the API with
    `curl -k`. Being admin, it can read root.
  - New: a ServiceAccount `mac-mini-backup` in `storage` with a Role `get` on
    `secrets/resourceNames: [minio-mac-mini-backup]` only.
  - Its token is a **[CRED]**: a bounded `kubectl create token --duration`, or a Secret-type token stored in the
    Mini keychain.
  - The script uses `--cacert` (the cluster CA, public) instead of `-k`, and no admin cert is written to disk.
  - The script becomes tracked in this repo as a separate commit and is installed in step 9, not before.

## 4. Sequence, checks and rollback

Every step is one action, followed by an automated check and a rollback if the check fails (AGR-109).

| Step | Commit / action | Check | Rollback |
|---|---|---|---|
| 0 | **done on main:** MinIO audit → Vector → Loki `{job="minio-audit"}`; Loki alert `MinioScopedKeyDeleteBurst` (Argus B4); tooling + no-op component | Vector and MinIO Ready; audit lines > 0 within 15 min; per-app volsync Secret hash identical before/after forced sync ×12 (Argus A2); 48 h baseline per `app` and `remotehost` → pod/ns | revert |
| 1 | **[CRED]** `keys-to-1password.sh volsync-canary` | readback: item, ACCESS_KEY, SECRET_KEY length 40 | archive the item |
| 2 | **[CRED]** `IAM_SET=volsync-canary run.sh apply` | Job Complete, restic pass, every N-* 403 | `run.sh remove` |
| 3 | merge the esphome commit (component already on main) | ES Ready; access-key hash ≠ root hash; manual RS trigger → Successful; audit shows `volsync-esphome` on prefix `esphome`; **restore drill with the new key** (wq-352 drill, files > 0) | revert the esphome commit, `just main sync-es home-automation esphome-volsync` |
| 4 | **[CRED]** `keys-to-1password.sh volsync-apps` + `IAM_SET=volsync-apps run.sh apply` | as steps 1 and 2, ×11 | as steps 1 and 2 |
| 5 | merge the 11 app commits, one app at a time | per app: next hourly RS Successful; hash ≠ root; audit shows that app's key | revert that one commit |
| 6 | **[CRED]** `keys-to-1password.sh backup-infra` + `IAM_SET=backup-infra run.sh apply`; push the `00-prereqs.sh` loop now | as steps 1 and 2, plus `barman-check` PASS (backups listed with the scoped key) | as steps 1 and 2 |
| 7 | merge `postgres16` commit | Cluster `ContinuousArchiving=True`; `SELECT pg_switch_wal()` → `last_archived_wal` advances within 5 min; on-demand `Backup` Completed | revert |
| 8 | merge mirror commit | `kubectl -n storage create job --from=cronjob/minio-offsite-mirror` Complete, both buckets synced, 0 errors | revert |
| 9 | merge Mini ExternalSecret + ServiceAccount/Role commit; **[CRED]** SA token on the Mini; install the tracked script (`--cacert`, no admin cert) | one run: post-check size > 0, prune ok; the token gets 403 on `secrets/minio-secret` | old script (`.bak`) |
| 10 | root Job: `mc version enable` + `mc ilm rule add --noncurrent-expire-days 30 --expire-delete-marker` on `volsync`, `cnpg-backups`, `mac-mini-backups`; then `VERSIONED=1` re-run of all 3 sets | `mc version info` Enabled; V1-V7 all PASS (403); next RS + mirror green; bucket sizes measured | `mc version suspend` |
| 11 | 48 h audit: **0** events with `app=~"other:.*"` outside the IAM Job windows, **and** no Vector/MinIO restart gap in the window; hash scan: root only in `storage/minio-secret`; tune `MinioScopedKeyDeleteBurst` from the per-key baseline | gate for step 12 | n/a |
| 12 | **[CRED]** root rotation via the vault write route, written to the **same** `minio` item (keeps per-app rollback, Argus B7); snapshot `/data/.minio.sys` first; rehearse on the test cluster (older MinIO encrypted IAM config with root); add the Loki alert on any `app=~"other:.*"` | MinIO Ready; `run.sh check` for all 5 sets; one RS, CNPG and mirror run green | old password back + restart |
| 13 | cleanup commit: hard-code `minio-volsync-${APP}` in the component. Root can no longer be selected, which also removes the root rollback (accepted, Argus B7) | flux-local render; ES Ready ×12 | revert |

Merge rule: never merge an app or ExternalSecret commit before its 1Password item exists. Otherwise
externalsecret-alerts fire and the Secret keeps its previous value.

## 5. Residual risks (not fixed here)

- `VOLSYNC_REPO_PASSWORD` is still shared by the 12 apps. The prefix scope prevents cross-app reads, but a new
  password per repo would need `restic key add`, which is another [CRED].
- ClusterSecretStore `onepassword-connect` serves every namespace except 4. Any namespace that may create an
  ExternalSecret can read any item.
- Argus H2/H3/M2/M3 on the DR scripts (capacity, UID 2000, `VOLSYNC_APPS` 7/17) remain open under wq-352.
- The Mini backup has no offsite copy (section 1).
