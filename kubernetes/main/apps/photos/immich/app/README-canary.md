# Immich phase 1: what must be true before `suspend: true` comes off

Everything under `kubernetes/main/apps/photos` is suspended (five Flux
Kustomizations). Order to unsuspend: `photos-network-policies`, `immich-db`,
`immich`, last `immich-route`. Unsuspend is its own commit.

1. NAS share `family-photos` exists on VDHNAS with Sander-owned Btrfs snapshots
   (hourly 48 h, daily 30 d); subfolder `library/` exists. Needs Sander's NAS
   admin hand (HLD 4.1), or an agreed admin route.
2. NFS export of `family-photos` limited to the worker node IPs, squash mapped
   to one dedicated uid, never `*`. Measure the squash result with a test file.
3. Replace the placeholder uid/gid 1500 in `helmrelease.yaml` with the squash uid.
4. ClusterSecretStore and the volsync repository secret work for APP
   `immich-db` (component `components/volsync` secrets); check the ExternalSecret
   renders.
5. Confirm label selectors (egress and Prometheus ingress added 2026-12-21; also the minio pod label `app.kubernetes.io/name: minio` in ns storage and the Hugging Face FQDN set) in `network-policies/app` against the real pods
   (`helm template` or live labels of the CNPG operator and prometheus pods).
6. Decide ML hardware: CPU (now) or OpenVINO on the iGPU, which jellyfin uses.
7. First admin account created in-cluster (port-forward) before the route is
   unsuspended; then Authelia OIDC per person (HLD 4.3) as a follow-up change.
8. Nightly DB dump: use Immich's own (v4 built-in "Database Dump": daily 02:00, last 14 kept, written to
   `backups/` on the library share = `family-photos/backups/`, `*.tmp` renamed when complete; vendor docs
   backup-and-restore). No second job. This repo adds `dump-check-cronjob.yaml` (03:30, read-only, newest finished dump
   must be under 26 h, over 1 KiB, valid gzip) and `prometheusrule.yaml` (ImmichDbDumpCheckFailed, NotRunning). Canary
   proof after unsuspend: Administration > Settings > Database Dump Settings shows enabled; run Create Database Dump
   once; `kubectl -n photos create job --from=cronjob/immich-db-dump-check x` gives OK. The VolSync snapshot of
   `immich-pg-1` and the barman copy (item 13) stay as the other two copies.
9. Mechanism for travel uploads (P-D6): WireGuard profile per person on the UDM
   (Heph, UniFi), no change to envoy-external.
10. Change line in `ops` (`./ops/ops change new`), canary with rollback:
    suspend again and delete the namespace PVC by hand if abandoned.
11. Note on timing: Immich v4.0.0 is a major release (2026-12-18); AGR-126 asks
    for two days after release, met by 2026-12-20.
12. ML models: egress is limited to Hugging Face (443). Better: pre-seed the
    model cache from a pinned revision with a recorded checksum and drop the
    FQDN rule. Open follow-up.
13. Database backup: DONE 2026-12-21. Bucket `immich-backups` (own bucket, so the Azure mirror of `cnpg-backups` and
    `volsync` never carries family data; the mirror also excludes immich-db and immich-pg), MinIO user `immich-pg` with a
    policy limited to prefix `immich-pg/` (proved: other prefix, other bucket and admin calls denied). Secret
    `immich-pg-backup` is SOPS-encrypted in `immich-db/app/secret.sops.yaml` (no 1Password item: the Connect token is
    read-only). The MinIO to Silo swap keeps the endpoint and the data directory (IAM users live in it), so this target
    does not move again.
14. Prometheus: ServiceMonitor `immich` (8081/8082) needs the prometheus pod
    label `app.kubernetes.io/name: prometheus` confirmed (same as item 5).
