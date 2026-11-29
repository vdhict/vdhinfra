# chg-2026-11-28-106 / wq-181: MinIO upgrade for the forge-pg prune failure (design)

Written 2026-11-28T17:40:26Z (date -u) by k8s-engineer (Heph). Phase: minio-upgrade-design. READ-ONLY.
Nothing was applied: no kubectl apply/patch/delete/create, no pod created, no mc write, no push, no 1Password access.
Input: 02-retention-cause-20261128T114222Z.txt (barman-cloud 3.14.0 / boto3 1.40.6 DeleteObjects -> MissingContentMD5
on MinIO RELEASE.2024-09-09T16-59-28Z). Constraint (team): the fix must NOT cause any deletion; the first real prune of
the ~66 days of forge-pg recovery points is a separate owner question.

## 0. Headline: the MinIO upgrade as briefed cannot be done with a vendor image

| check (2026-11-28 ~17:30Z) | result | how |
|---|---|---|
| upstream repo minio/minio | **archived**; README: "THIS REPOSITORY IS NO LONGER MAINTAINED", alternatives "AIStor Free / AIStor Enterprise" | api.github.com/repos/minio/minio (`archived: true`), raw README on master |
| last GitHub release | RELEASE.2025-10-15T17-29-55Z, **0 assets**, notes say build it yourself (`make docker`) | releases API |
| last release with binary assets | RELEASE.2025-09-07T16-13-09Z (48 assets) | releases API |
| quay.io/minio/minio (any tag, incl. OUR running tag and digest) | **HTTP 401** to an anonymous pull token; control quay.io/prometheus/node-exporter:latest = 200 | registry v2 manifest GET with anonymous token |
| docker.io/minio/minio (any tag) | **HTTP 401**; hub API for the repo = 404; repo no longer listed under the minio namespace; control library/alpine = 200 | registry-1.docker.io v2 + hub API |
| ghcr.io/minio/minio | 403; control ghcr.io/cloudnative-pg/postgresql:16.9-22 = 200 | ghcr v2 |
| quay.io/minio/aistor/minio | 200 (publicly pullable), latest = sha256:107cf2014a9583c74c11e3cdbd6903d89c2244355886b89ce532f4ecae9c23f3; this is the commercial AIStor product line, licence terms not reviewed | quay v2 |

Consequences:
1. **There is no published community image to upgrade to.** The newest release that would fix the bug and had an
   image is RELEASE.2025-09-07T16-13-09Z, but its image cannot be pulled anonymously any more, so I cannot give a
   verified tag@sha256 and the cluster could not pull it. Item 1 of the brief is a STOP, not a pick.
2. **Availability risk found on the way (today, independent of this change):** the running image
   quay.io/minio/minio@sha256:1ca1b68b0d8bff8eda22e11eafb9243d65b143e4c3e3f63bcf412c5df8464125 is cached on all three
   workers (talosctl image list: node01 2026-04-07, node02 2026-05-17, node03 2026-04-07) and Spegel can share it
   between nodes, imagePullPolicy IfNotPresent. If kubelet image GC evicts it everywhere or a worker is rebuilt, MinIO
   cannot start again: every VolSync repo, both CNPG archives and the off-site mirror stop. Proposal (own small change):
   copy that exact digest unchanged (`crane copy`, no rebuild, so not a derived image) into the forge registry and
   point the HelmRelease at the copy with the same digest. Record the vendor digest next to it.
3. Bug-fix provenance (from source, so a later target choice can be checked):
   - RELEASE.2024-09-09 and RELEASE.2025-01-18 cmd/bucket-handlers.go DeleteMultipleObjectsHandler:
     `if _, ok := r.Header[xhttp.ContentMD5]; !ok { ... ErrMissingContentMD5 }` (fails our case).
   - From **RELEASE.2025-01-20T14-49-07Z** (PR #20855 "Add Full Object Checksums and CRC64-NVME"):
     `if !validateLengthAndChecksum(r)`; cmd/utils.go accepts Content-MD5 OR any x-amz-checksum-* header
     (hash.GetContentChecksum). Same code in 2025-09-07 and 2025-10-15. boto3 >= 1.36 sends x-amz-checksum-crc32,
     so any release >= 2025-01-20 accepts barman's DeleteObjects.

## 1. Target options (decision for Atlas; owner where marked)

| option | what | fixes delete | vendor-image rule (AGR feedback) | cost / risk |
|---|---|---|---|---|
| T1 community RELEASE.2025-09-07T16-13-09Z | last release that had images | yes | image not pullable: would need a copy obtained elsewhere or a self-build | upstream archived: no security fixes after 2025-10-15 (that release fixed GHSA-jjjj-jwhf-8rgr and has no image). Not recommended. |
| T2 self-build RELEASE.2025-10-15T17-29-55Z from the upstream tag on the forge | unchanged upstream source, `make docker`, digest pinned | yes | conflicts with "follow the vendor; no derived images" -> needs an explicit exception | we become the maintainer of a dead project; same archived-project problem |
| T3 AIStor Free (quay.io/minio/aistor/minio) | vendor's current product; 2025-05-24 notes: "AiStor binaries are backwards compatible ... upgrade your existing open source deployment" | very likely (successor code base); not verified | vendor image: yes | **owner question**: licence acceptance / registration with the vendor = speaking for the owner outside + possibly money. Licence, single-node xl-single support and telemetry not reviewed. |
| T4 replace MinIO (Rook-Ceph RGW, Garage, SeaweedFS ...) | new S3 backend, migrate ~25 GiB + 17 restic repos + 2 barman paths | yes | depends | own design, high risk, large; but is the long-term answer to "archived upstream" |
| **T5 client side: barman >= 3.16 (no MinIO change)** | barman 3.16.0 (2025-10-03) added "S3 Object Deletion Fallback": on MissingContentMD5 it retries with Content-MD5; 3.16.2/3.17.0 widened the match. The barman-cloud plugin v0.16.0 sidecar pins **barman==3.20.1, boto3 1.43.126** (plugin repo containers/sidecar-requirements.*). | yes (by release notes; to be proven in the canary) | vendor images only | already planned: it is step 5-6 of 01-design (plugin migration, Argus GO with C1-C12). No MinIO restart at all. |

**Recommendation: T5 for the prune bug, T4 (or T3 after an owner decision) as its own track for the archived MinIO, and
the image copy from section 0 point 2 now.** T5 needs no MinIO change, so it carries no MinIO format/IAM rollback risk.

Important consequence for the guard: **anything that brings barman >= 3.16 to forge-pg unblocks the prune**, not only a
MinIO upgrade: the plugin migration, or a Renovate bump of the forge-pg operand image (devtools/forge-pg is NOT in the
no-automerge list of .renovaterc.json5; database/postgres16 and database/cloudnative-pg are). So the guard in section 2
must land first and on its own, whatever target is chosen.

## 2. No-prune guard (lands first, own commit, verified live before any fix)

Barman recovery-window rule: a backup is obsolete only when a NEWER backup also ends before (now - N days); barman then
deletes the obsolete backups and the WAL before the oldest kept one. No obsolete backup -> no DeleteObjects call at all
(no backup and no WAL deleted).

Measured (kubectl, 17:3xZ): 70 Backup CRs, all completed. Oldest 20260923T105001 (ended 2026-09-23T10:50:05Z),
second-oldest 20260924T031000 (ended 2026-09-24T03:10:04Z). forge-pg retentionPolicy 14d, firstRecoverabilityPoint
2026-09-23T10:50:05Z.

| guard value | first backup that becomes obsolete | first possible delete (UTC) |
|---|---|---|
| 14d (today) | ~56 backups | next backup after the fix |
| **120d** | 20260923T105001, when 2026-09-24T03:10:04Z < now-120d | **2027-01-22, at the 03:10 maintenance** |
| 180d | same | 2027-03-23 |

- Change: kubernetes/main/apps/devtools/forge-pg/app/cluster.yaml `spec.backup.retentionPolicy: "120d"` with a comment
  "no-prune guard chg-2026-11-28-106; owner decides real retention before 2027-01-20". Keep it in the ObjectStore spec
  too if the plugin migration lands while the guard is active (plugin retention reads ObjectStore.spec.retentionPolicy).
- No pod restart expected (retentionPolicy is read at backup time by the instance manager); the post-check asserts
  restartCount and pod UIDs unchanged.
- Readback before anything else moves: `kubectl -n devtools get cluster.postgresql.cnpg.io forge-pg -o
  jsonpath='{.spec.backup.retentionPolicy}'` = 120d after Flux reconciled from main (`git cat-file -e` on origin/main).
- **postgres16:** leave at 7d. Its image 16.6-3 ships barman 3.11.1 / boto3 1.35.68 (sends Content-MD5) and prunes
  today (firstRecoverabilityPoint 2026-11-21T02:42:53Z). T5 does not touch it; a MinIO >= 2025-01-20 would still
  accept Content-MD5, so its behaviour would not change either. Its own plugin migration (before any CNPG 1.31 PR)
  keeps 7d deliberately: that chain already prunes, so there is no backlog to protect.
- **MinIO lifecycle / versioning (checked, read-only):** each bucket's .minio.sys/buckets/<b>/.metadata.bin/xl.meta read
  via `kubectl exec ... cat` and only marker counts printed. All 7 buckets (cnpg-backups, family-ai-volsync,
  forge-backups, forge-volsync, mac-mini-backups, thanos, volsync): LifecycleConfigXML field present but empty (0
  `<LifecycleConfiguration`, 0 `<Expiration`), 0 versioning Enabled, 0 object-lock, 0 replication config.
  Control: PolicyConfigJSON field found in every file, so the parse sees the fields. (mc could not be used: the MinIO
  pod has a read-only root FS and no writable mc config dir.) **No ILM rule can delete anything.**
- Other deleters, for completeness: minio-offsite-mirror is `rclone sync` (deletions mirror) but only for
  cnpg-backups and volsync, never forge-backups; restic forget/prune in VolSync touches only restic repos.

## 3. Alert CNPGRetentionNotPruning (+ guard-expiry companion)

File: kubernetes/main/apps/devtools/forge-pg/app/prometheusrule.yaml (Prometheus ruleSelector is `{}`, so any
PrometheusRule is loaded; follow the labels of database/postgres16/app/prometheusrule.yaml). Thresholds track the
policy in force: forge-pg 120d + 2d while the guard is active.

```yaml
groups:
  - name: cnpg-retention
    rules:
      - alert: CNPGRetentionNotPruning
        # oldest recovery point older than retentionPolicy + 2d; 0 = non-primary pods, filtered out
        # forge-pg threshold = guard 120d (chg-2026-11-28-106); set back to <policy>+2 when the owner decides
        expr: |
          (time() - max by (namespace, job) (cnpg_collector_first_recoverability_point{job="devtools/forge-pg"} > 0)) > (120 + 2) * 86400
          or
          (time() - max by (namespace, job) (cnpg_collector_first_recoverability_point{job="database/postgres16"} > 0)) > (7 + 2) * 86400
        for: 6h
        labels: { severity: warning }
        annotations:
          summary: "{{ $labels.job }}: oldest recovery point {{ $value | humanizeDuration }} old, retention is not pruning"
          description: "Check the instance log for 'Error invoking barman-cloud-backup-delete'."
      - alert: CNPGRetentionGuardExpiring
        # the no-prune guard starts deleting at ~120d; owner decision needed before then
        expr: |
          (time() - max by (namespace, job) (cnpg_collector_first_recoverability_point{job="devtools/forge-pg"} > 0)) > 110 * 86400
        for: 1h
        labels: { severity: warning }
        annotations:
          summary: "forge-pg: no-prune guard (120d) starts deleting recovery points in ~10 days; owner retention decision due"
```

Why it stays quiet: today forge-pg's oldest point is 66.3 d (< 122 d) and postgres16's 7.6 d (< 9 d). With the guard,
forge-pg would only exceed 122 d if pruning were still broken on 2027-01-24, which is exactly when it should fire.
The companion fires on ~2027-01-12 (110 d) so the owner question cannot silently expire. Warnings go to ntfy by day and
silently at night (AGR-074). Validation in the canary: `promtool check rules` in prometheus-kube-prometheus-stack-0
(earlier version: SUCCESS) and `promtool query instant` of each expr = empty.
`$labels`/`$value` are not `${...}`, so Flux postBuild leaves them alone.

## 4. Order, canary, post-checks, rollback

Steps are one call each; each writes its own change-log line ("AGR-109: tests are the gate").

| # | step | automated check | auto-rollback |
|---|---|---|---|
| 1 | **Guard** commit (section 2) + **alert** commit (section 3), pushed to main | Flux ks forge-pg Ready on the main sha; retentionPolicy=120d; pod UIDs/restarts unchanged; promtool + both alert exprs empty | git revert + Flux |
| 2 | **Dry run under the guard**, before any fix: throw-away pod in devtools with the forge-pg operand image and the forge-pg-backup-secret env (labels/netpol as the chg-104 drill), runs `barman-cloud-backup-delete --dry-run --retention-policy "RECOVERY WINDOW OF 120 DAYS" --endpoint-url http://minio.storage.svc.cluster.local:9000 s3://forge-backups/forge-pg forge-pg`; also `barman-cloud-backup-list` (count 70+) | 0 lines "Skipping deletion ... due to --dry-run" / 0 backup IDs listed; list count = Backup CR count. Write-once evidence file. | pod deleted by its own reviewed teardown script; nothing else changed |
| 3 | **Pre-fix copy** (no Synology snapshot exists: cmdb storage.synology_nas says 0 Btrfs snapshots, Snapshot Replication not installed). Copy `.minio.sys` (404 KiB) + `forge-backups` (1.2 GiB) off the NAS: read-only pod mounting PVC minio-nfs readOnly, `tar -C /data -cf - .minio.sys forge-backups` streamed via kubectl exec to the Mini, encrypted on the fly with `age -r <repo age recipient>` (the IAM files hold the scoped users' secret keys in plaintext), sha256 recorded. Plus one on-demand run of minio-offsite-mirror (covers cnpg-backups + volsync). If the owner prefers a NAS-side snapshot: installing Snapshot Replication is a NAS change of its own. | archive sha256 + byte count recorded; `age -d | tar -t | wc -l` equals the in-pod object-file count; mirror Job Complete | n/a (copy only) |
| 4 | **The fix.** Under T5: the plugin migration of 01-design steps 5-6 (its own gates, Argus C1-C12). Under T2/T3: HelmRelease image tag@digest only, at a quiet minute (not 02:30-03:40, 04:30, :00/:15), with the cached old image kept warm. | **post-check `hack/ops/chg-2026-11-28-109-postcheck.sh <change-ts>`** (on main): 17/17 VolSync sources synced after the change, both CNPG clusters ContinuousArchiving=True and lastSuccessfulBackup fresh, minio-offsite-mirror within 26 h, 0 MinIO error/denied/fatal lines, LB 9000 open/9001 closed. Plus for T2/T3: `minio --version` = target, `.minio.sys/format.json` still xl-single v3. | T2/T3: HelmRelease remediation (retries 3) or git revert of the image commit + Flux. T5: per 01-design step 6. |
| 5 | **On-demand forge-pg backup** `forge-pg-chg106-postfix` (same method as the ScheduledBackup). Retention runs right after it. | Backup completed; instance log has "Applying backup retention policy" and **no** "Error invoking barman-cloud-backup-delete" (proves deletes now work) and no "Deleting backup"; Backup CR count = before + 1; firstRecoverabilityPoint unchanged (2026-09-23T10:50:05Z) | if ANY backup id disappeared: stop, incident, restore that prefix from the step-3 copy |
| 6 | **Dry run again** (step 2 command, post-fix) | 0 deletions under 120d; the WAL prefix object count unchanged vs step 2 except new WAL | as step 5 |
| 7 | 24 h later: post-check script again + the 03:10 ScheduledBackup line in the log | PASS; alert rules still empty | - |

**MinIO downgrade safety (T2/T3 only):** MinIO does not support downgrades. Between 2024-09-09 and 2025-10-15 the
release notes show no backend-format or IAM-format migration (format.json xl-single v3 here); changes that matter:
2025-05-24 strips the embedded console to an object browser and removes LDAP/OIDC logins (not used here; console is
already off the LAN LB and its ingress is disabled on main, chg-109), drops boringcrypto; 2025-04-22 reworks
MINIO_KMS_SECRET_KEY handling (we set no KMS; the image's default MINIO_KMS_SECRET_KEY_FILE points to a file that does
not exist). Rolling back the image is therefore expected to be safe only if no IAM write happened in between and the
.minio.sys copy from step 3 exists; the post-check must also show .minio.sys/config unchanged in type (plaintext JSON,
not encrypted). Under T5 none of this applies.

## 5. Risk and what Argus checks

- **T5 path:** risk stays as reviewed in 01-design (medium; shared plugin operator keeps its gate). The guard + alert
  commits are **medium** (CNPG spec value + a new rule; no restart). The pre-fix copy creates an encrypted file with IAM
  secrets on the Mini: Argus checks its location, recipient and removal route (reviewed script, no inline rm).
- **T2/T3 path:** **high** (shared storage backend for every backup client, archived upstream or new licence, no
  supported downgrade). T3 additionally needs the owner (licence/registration = speaking for him; possibly money).
- **Image-copy proposal (section 0.2):** medium; touches the forge registry = shared resource, gate kept.
- Argus to check: (1) guard value and date (120d -> first delete 2027-01-22) and that it lands BEFORE any barman >= 3.16
  reaches forge-pg, including via Renovate on devtools/forge-pg; consider adding that path to no-automerge; (2) step-2/6
  dry-run commands use the scoped identity, not root, and print no secret; (3) the encrypted copy in step 3; (4) the
  alert thresholds and the guard-expiry companion; (5) the target choice T5 vs T2/T3/T4 and the archived-upstream
  posture of MinIO itself (no security fixes, image unpullable).

## Owner questions this design raises (via Atlas; none blocks the guard)
1. Real retention for forge-pg and the first prune of the 2026-09-23.. backlog (before 2027-01-20).
2. MinIO's future: AIStor Free (licence) or a replacement backend (T4).

Commands used (read-only): kubectl get/exec cat|ls|du|env-names, talosctl image list, curl to GitHub API/raw and the
quay/docker/ghcr registry v2 APIs with anonymous tokens. Client data: none. Names no client or person. No secret values
printed (env names only; bucket metadata reduced to marker counts).
-- Heph
