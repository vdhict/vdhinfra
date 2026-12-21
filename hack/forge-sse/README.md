# G1 row a: back-up encryption (MinIO SSE-S3, static key)

Card tsk-2026-09-15-013, row a. Prepared 2026-12-21 by Heph (ops-build). Nothing here has touched the cluster: the
live state was measured read-only, the scripts were tested against fake `kubectl` and `op` (`test/run.sh`).
Claims are labelled measured (M), derived (D) or reported (R).

## 1. The true gap (measured on the live cluster, 2026-12-21)

| data | where | encrypted at rest? | evidence |
|---|---|---|---|
| forge-pg base backups and WAL (barman, gzip) | bucket `forge-backups`, prefix `forge-pg/forge-pg`, 1.9 GB, 93 base backups | **No, plaintext gzip** | M: part file of the oldest base backup starts with `1f8b` after MinIO's 32-byte bitrot hash; `xl.meta` has no Server-Side-Encryption key |
| forgejo data (git repos, LFS, attachments) | bucket `forge-volsync`, 23 GB, restic repo `forgejo` | **Yes, client side** (restic AES-256 + Poly1305, key from RESTIC_PASSWORD) | M: repo has `keys/`, `config`, `index`, `snapshots`; design doc chg-2026-11-28-106 §1 confirms its own password in 1P `minio-forge-volsync` |
| MinIO IAM (secret keys of forge-pg, forge-volsync, family-ai-volsync, 3 ha-twin users) | `/data/.minio.sys/config/iam` on the NFS share | **No**: identity file of forge-pg holds `secretKey` in clear | M |
| other buckets: cnpg-backups (postgres16, 25 GB, mirrored to Azure), volsync (7.8 GB), family-ai-volsync, mac-mini-backups, thanos, ha-twin-seed | same share | restic repos yes (client side); postgres16 barman no | M/D, out of scope for row a |

So the real gap is exactly: **the forge-pg barman chain and the MinIO IAM**. The restic side of the forge is already
encrypted and needs no change (a bucket default there would be defence in depth only, not done).
Who writes where (M): CNPG barman `forge-pg` (scoped user `forge-pg`) to `forge-backups`; VolSync restic `forgejo`
(scoped user `forge-volsync`) to `forge-volsync`; `minio-offsite-mirror` (root, 04:30) copies only `cnpg-backups` and
`volsync` to Azure, never `forge-backups`. postgres16 and the other 16 VolSync sources still use MinIO root (M).

## 2. Design choice and why

**Chosen: MinIO SSE-S3 with a static key (`MINIO_KMS_SECRET_KEY_FILE`), plus the per-request AES256 header from the
barman config (fail-loud), plus the bucket default on `forge-backups` only, on a new chain `forge-pg-enc1`.**
This is Argus option A+B (ops/evidence/chg-2026-11-28-106/argus-20261128T113907Z.txt), re-checked now.

- Static key vs KES: no KES server to run, works on a single node, no TLS needed (D from MinIO source, design doc §1:
  only SSE-C needs TLS served by MinIO itself). M: the running binary knows `MINIO_KMS_SECRET_KEY_FILE`.
- SSE-S3 vs SSE-C: SSE-C would put the key client-side, but needs MinIO serving TLS: a high-risk flip for about 20 clients.
  Deferred, as Argus agreed.
- SSE-S3 vs client-side: barman has no client-side encryption and cannot cover WAL otherwise; restic is already client-side.
- **Decoupled from the plugin migration (wq-177).** The in-tree `barmanObjectStore` already supports
  `wal.encryption` and `data.encryption: AES256`. So row a no longer waits for the barman-cloud plugin (M: plugin is NOT
  installed, no `barmancloud` CRD, CNPG still 1.30.2, forge-pg image barman 3.14.0 / boto3 1.40.6). The plugin migration stays
  its own change before CNPG 1.32 (Argus C3.4: before any 1.31 PR); its ObjectStore must carry the same
  `serverName: forge-pg-enc1` and `encryption: AES256`.
- MissingContentMD5 (wq-179/181): not affected by SSE and not fixed by it. Still true (M): firstRecoverabilityPoint
  2026-09-23, 93 Backup CRs, guard `retentionPolicy: 120d` live, so nothing is pruned before 2027-01-22. The new chain
  uses the same retention mechanism, so pruning on enc1 stays unproven until barman 3.16 or later (plugin v0.16 carries 3.20.1).
  MinIO upstream is archived, there is no pullable community image (chg-2026-11-28-106 doc 03); not a blocker for SSE.
- What it does NOT close (stated, not hidden): MinIO decrypts for any authorised GET, so MinIO root or the `forge-pg`
  credential still read the data, and a devtools compromise still reads everything (T2, T3). It closes T1: stolen or RMA'd
  disk, NAS copy, an NFS mount of `/volume1/minio` from the /23.

## 3. Argus C1 to C12 and where each stands

| C | condition | status now |
|---|---|---|
| C1 | owner yes for RO users, key, new vault, offline copy, rotations, purge | The card says the team decides (AGR-072). The 1Password writes still need Sander's hand (AGR-003: agents do not write 1P, the Connect token is read-only): one script, section 7. RO users: not done (M: no `forge-*-ro` policy or user exists, IAM users are 6). Purge: separate owner question |
| C2 | key in a vault `mypka-agents` cannot read, own store | Prepared: vault `home-infra-kms`, store `onepassword-kms` scoped to namespace `storage`, token item in `home-infra`, which `mypka-agents` CAN read: the token is therefore an extra reader path to the key (open choice, section 9 item 7). The 403 test needs the vault to exist: after Sander's step |
| C3 | independent offline copy, hash proof before step 3 | Sander's script writes it and prints MATCH; `00-preflight.sh` compares the cluster hash with his |
| C4 | DR runbook asset and rebuild order | In commit 1 (asset #13, order line) |
| C5 | ExternalSecret `deletionPolicy: Retain`, mount not optional | In commit 1 and 2; preflight refuses anything else |
| C6 | snapshot of `.minio.sys`, IAM frozen, mtimes after start | `cfgbaseline.py before/after` (hash of every config file); NAS snapshot: the DSM login from my shell failed (1Password Connect error, M), so Larry takes or lists the Synology snapshot of `/volume1/minio` with `nas-snapshot-lock.py` or DSM before commit 2; if no snapshot is possible the rollback note becomes "not reversible" |
| C7 | read-only disk-proof with positive control | `atrest.py` and the canary proof: control must be valid, otherwise the result does not count (Argus L3) |
| C8 | alert on missing WAL and plugin errors | Existing rules cover the new chain (M, live PrometheusRule `forge-monitoring`: ForgePgBackupStale, ForgePgBackupFailed, ForgePgWalArchivingFailing, ForgePgWalArchivingStale). With the AES256 header a missing key makes archiving fail, which fires ForgePgWalArchivingFailing. No plugin sidecar exists yet |
| C9 | rotate every scoped identity after the KMS start | Half done by `35-iam-rewrite.sh` (same secrets, rewritten encrypted, closes the live volume). True rotation needs new 1P items: Sander's hand, open item. The 3 ha-twin users are not ours to rewrite |
| C10 | retention cause, alert, one real prune on enc1 | Cause known (MissingContentMD5), alert and guard live; prune proof is a day-15 check of the plugin change |
| C11 | purge of the plaintext chain, NAS copies | Owner decision, not in this plan. Row a stays "partly closed" until done and NAS snapshots of the plaintext chain are listed and aged out |
| C12 | follow-up tickets (delete-less writer, console 9001, trivy, mirror rule) | Not blockers. M: console 9001 is on the ClusterIP only, the LB exposes 9000 |

## 4. What is in the branch

Commit 1 (key plumbing, no MinIO change), commit 2 (MinIO reads the key: the only step that restarts MinIO), commit 3
(forge-pg writes the encrypted chain). Each commit is mergeable on its own, in order; Larry merges, nothing here pushes main.

| file | does | changes cluster? |
|---|---|---|
| `stores/kms/*`, `install.yaml` | store `onepassword-kms`, token ExternalSecret, own Flux Kustomization | via Flux (commit 1) |
| `storage/minio/app/kms-externalsecret.yaml` | Secret `minio-kms`, Retain | via Flux (commit 1) |
| `docs/runbooks/disaster-recovery.md` | asset 13, rebuild order | no |
| `hack/forge-sse/sander-kms-key.sh` | vault, grant, token, key, offline copy, hash proof | Sander, 1Password only |
| `00-preflight.sh key/restart/chain` | read-only gate | no |
| `10-canary.sh` + `canary.yaml` | two throw-away MinIO in namespace `sse-canary`: mc, restic, barman, disk proof, negative control | YES (own namespace only) |
| `cfgbaseline.py` | before/after hash of `.minio.sys/config` | no |
| helmrelease.yaml edit | `MINIO_KMS_SECRET_KEY_FILE` plus Secret mounted at `/kms` | via Flux (commit 2), restarts MinIO |
| `25-after-restart.sh` | post-check after the restart | no |
| `30-bucket-encrypt.sh` | bucket default SSE-S3 on `forge-backups` only | YES (a Job, MinIO bucket metadata) |
| `35-iam-rewrite.sh` | re-apply `hack/minio-iam` sets forge and family-ai | YES (MinIO IAM) |
| cluster.yaml edit | `serverName forge-pg-enc1`, `wal` and `data` `encryption: AES256` | via Flux (commit 3) |
| `40-chain.sh` | first encrypted base backup (one Backup CR), proof | YES (one CR) |
| `50-verify.sh` + `atrest.py` | proof of ciphertext at rest | no |
| `90-rollback.sh` | per stage rollback plan, bucket clear | `bucket-clear` only |
| `test/run.sh` | offline tests, fake tools | no |

## 5. User impact and the canary

MinIO is a single pod with strategy Recreate (M): commit 2 restarts it. For about 30 to 60 seconds every S3 client sees
connection errors: VolSync movers of 17 sources (Home Assistant, photos, family apps, forge, media), CNPG barman of
postgres16 and forge-pg (WAL archiving retries, no loss; the WAL stays on the PVC until archived), the off-site mirror.
VolSync retries at its next schedule. Home Assistant itself keeps running; only its backup run pauses. Run in a quiet
minute (preflight refuses while a mover runs), not at :00 or :15, not 02:30, 03:10, 04:30, only 08:00 to 22:59.
Commit 1 and 3 and the IAM rewrite do not restart MinIO.

The canary (`10-canary.sh run`) tests the exact production configuration on a throw-away copy first: same image digest,
key as a file, bucket default, per-request header, restic init/backup/forget-prune/check/restore, barman WAL archive and
a real base backup with `-e aes256`, a negative control (header refused when no KMS), and the disk proof with positive
controls. Production is not touched. The one thing the canary cannot show is the restart pause of the real MinIO; that is
what the preflight, the baseline and the post-check cover.

## 6. Exact order, after 08:00 (Larry; times Europe/Amsterdam)

Step 0 is Sander's (section 7). Everything else is Larry's.

```bash
cd ~/Code/homelab-migration/vdhinfra && git pull --ff-only origin main && H=hack/forge-sse   # after commit 1 is on main
EV=ops/evidence/<chg>            # write-once evidence files live here; KUBECTL is the Mini's read/write kubectl
bash $H/test/run.sh                                      # 0. offline tests must be green

# 1. canary on the throw-away MinIO (cluster: namespace sse-canary only)
bash $H/10-canary.sh check && bash $H/10-canary.sh run | tee $EV/10-canary.txt ; bash $H/10-canary.sh teardown

# 2. key plumbing (needs Sander's script done): merge commit 1 to main (ff), wait for Flux, then
EXPECT_KEY_SHA8=<sha8 from Sander> bash $H/00-preflight.sh key | tee $EV/20-key-preflight.txt

# 3. before the restart: DSM snapshot of /volume1/minio (note its name and time in $EV/25-snapshot.txt, it must name
#    /volume1/minio and be younger than 6 hours), baseline, gate (EXPECT_KEY_SHA8 or KEY_SHA8_FILE is REQUIRED, not optional)
python3 $H/cfgbaseline.py before $EV/25-config-baseline.txt
EXPECT_KEY_SHA8=<sha8> SNAPSHOT_EVIDENCE=$EV/25-snapshot.txt bash $H/00-preflight.sh restart | tee $EV/25-preflight.txt
#    merge commit 2 to main (ff). Flux restarts MinIO (30-60 s pause)
bash $H/25-after-restart.sh $EV/25-config-baseline.txt | tee $EV/25-after.txt

# 4. gate for commit 3, about 70 minutes after the restart: the running pod has the key file AND every ReplicationSource
#    synced after the pod started (hard conditions), key hash again equal to Sander's offline copy
EXPECT_KEY_SHA8=<sha8> bash $H/00-preflight.sh chain | tee $EV/30-chain-gate.txt

# 5. encrypted chain: merge commit 3 to main (ff), wait for Flux, then
bash $H/40-chain.sh | tee $EV/40-chain.txt

# 6. only now the bucket default and the IAM rewrite (both refuse before the first encrypted base backup; from the bucket
#    default on, rolling back commit 2 is no longer safe, so it comes after commit 3, never before)
bash $H/30-bucket-encrypt.sh | tee $EV/30-bucket.txt
bash $H/35-iam-rewrite.sh $EV/35-iam | tee $EV/35-iam-summary.txt

# 7. proof, then again the next day after the 03:10 run
bash $H/50-verify.sh | tee $EV/50-verify.txt
```

Restore proof (Argus step 7): the 2026-11-28 drill in `hack/ops/chg-2026-11-28-104/` with `04-pg-recovery.yaml` changed to
`serverName: forge-pg-enc1` and the read-only identity, targetTime after the first encrypted backup; MinIO decrypts for the
reader, no key is needed in the scratch namespace. Not run here (cluster change).

## 7. Sander's one step (smallest possible)

On the laptop with `op` signed in, in his own terminal (about 2 minutes, one Touch ID):

```bash
./hack/forge-sse/sander-kms-key.sh --offline /Volumes/<USB-stick>/minio-kms.key
```

It creates vault `home-infra-kms` (only Sander in it), grants it to the Connect server, stores a read-only token for that
vault as item `op-connect-token-home-infra-kms` in `home-infra`, creates item `minio-kms-static` (field
`MINIO_KMS_SECRET_KEY`) in `home-infra-kms`, writes the offline copy, and prints `MATCH` plus `KEY SHA8: xxxxxxxx`.
Then: take the USB stick off the Mini and off the NAS and store it offline (safe, drawer at another place), and tell Larry
the 8 hex. Proof later, any time: `./sander-kms-key.sh --verify-offline /Volumes/<USB>/minio-kms.key` prints MATCH or
DIFFERENT. Add `--age-recipient age1...` to get an age-encrypted file instead of a plain one. The key is never printed.

## 8. Rollback

`90-rollback.sh plan`. In short: reverse order, each stage a `git revert` on main (never amend a pushed commit). The key
Secret and the 1Password items are never deleted. Rolling back the MinIO env (commit 2) is safe only while no IAM write
happened since the restart (`25-after-restart.sh` proves it; `35-iam-rewrite.sh` ends that window) and the bucket default
is not set (`30-bucket-encrypt.sh` ends that window). After that, fix forward.
What a revert really does to the key Secret (measured and derived 2026-12-21): the ExternalSecret has `creationPolicy:
Orphan`, so the Secret carries no ownerReference and Kubernetes never garbage-collects it when the ExternalSecret is pruned;
the Flux inventory of Kustomization `minio` holds only the ExternalSecret and the HelmRelease, never a Secret, so a Flux
prune does not touch it either. Reverting commit 1 therefore leaves `storage/minio-kms` in place; only a hand `kubectl
delete secret` would remove it, and that is never done.
Objects written with SSE-S3 are unreadable without the key; that is the point.

## 9. Open items

1. Sander: the script in section 7, and later the IAM secret rotation (new 1P values) so plaintext secrets in NAS snapshots die.
2. Owner decision: purge of the plaintext chain `forge-backups/forge-pg/forge-pg` (irreversible, his data) and listing of NAS snapshots holding it (C11).
3. RO MinIO users `forge-pg-ro`, `forge-volsync-ro` (plan point 1) do not exist yet; policies were designed in chg-2026-11-28-106 §5 but are not in `hack/minio-iam/policies`.
4. Plugin migration (wq-177) before CNPG 1.32 with the same `serverName` and `encryption`; postgres16 has the same gap (own change; its bucket is mirrored to Azure).
5. The 3 ha-twin MinIO identities stay plaintext on the share (not ours).
7. Owner choice (Argus finding 7): the Connect token item for `home-infra-kms` sits in vault `home-infra`, which `mypka-agents` can read, so those agents can reach the key through it. Options: accept (read-only token, agents never print secrets) or keep the token in a vault they cannot read, which needs a second Connect store. Not decided here.
6. The DSM login from the Mini failed in my shell (1Password Connect error); the snapshot of `/volume1/minio` before commit 2 needs a working session.
