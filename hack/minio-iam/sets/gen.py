#!/usr/bin/env python3
"""Render the per-app MinIO identity sets (inc-2026-09-20-002, design
docs/design/minio-per-app-users-20261216.md).

Writes static, reviewable files; run it again after editing the tables below:
    python3 -I hack/minio-iam/sets/gen.py

Output (committed, selected sets included by Flux via minio-iam-rest):
    hack/minio-iam/policies/<policy>.json
    hack/minio-iam/sets/<set>/{kustomization,externalsecret,job}.yaml

No credentials are generated here. See docs/runbooks/disaster-recovery.md §A.5a for incremental sets.
"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent  # hack/minio-iam

MC = "docker.io/pgsty/mc:RELEASE.2026-12-16T00-00-00Z@sha256:6dbd022bd3c11bad8242646240b8fcd28f6facc1121b3616f6d0a49771f05080"
# CNPG operand image of postgres16 (digest of the running pod, 2026-12-16):
# its barman-cloud binaries are the ones that must work with the scoped key.
CNPG_PG = "ghcr.io/cloudnative-pg/postgresql:16.6-3@sha256:4c63c316568d673545818b606175b34c763508098112665318de6f4bc4794dfc"
VOLSYNC = "quay.io/backube/volsync:0.13.1@sha256:b2e36d392fa557383066f41828b9737cde0433250b65e1a9fc2301568979a1e4"

# The 12 VolSync apps that still use MinIO root (measured 2026-12-16).
VOLSYNC_APPS = [
    "esphome",  # canary
    "home-assistant", "mealie", "node-red", "zigbee2mqtt", "zwave-js-ui",
    "plex", "radarr", "dispatcharr", "jellyfin", "ntfy", "vikunja",
]
# Thread and Matter (tsk-2026-12-02-126): own apps from the start, set volsync-thread.
THREAD_APPS = ["otbr", "matter-server"]
# Sets volsync-photos (immich-db, still root) and volsync-family (the five family-ai repos
# that shared one user), tsk-2026-12-16-104. No 1Password: the Jobs read minio-iam-keys-<set>.
FAMILY_APPS = [f"hermes-profiel-{n}" for n in (1, 2, 3, 4)] + [
    "open-webui", "gezinsdienst", "family-cloud-digest-state",
    "hermes-cloud-spend-shared", "hermes-profiel-cloud-spend-3",
]
# Tenant backups, set volsync-mypka (tsk-2026-12-22-515). Keys: 1Password vault mypka-cluster, staged by keys-mypka.sh.
# Only keukenbord uses the mirrored bucket. Add new tenants to the in-house list.
MYPKA_BUCKET = "mypka-volsync"
MYPKA_LOCAL_APPS = [
    "ortho", "school", "tennis", "voetbal", "travel-vdh", "trip-autopilot",
    "flight-checkin", "weerbutler", "teamregie", "mypka-runner", "print3d-work",
]
MYPKA_APPS = ["keukenbord", *MYPKA_LOCAL_APPS]
DESKTOP_APPS = ["desktop-vm"]
HOME_APPS = [
    "headscale", "evcc", "evcc-state", "mosquitto", "music-assistant",
    "scrypted", "calibre", "qbittorrent", "pgadmin",
    # The retired node-red identity is still in volsync-apps. Keep that repo separate.
    "home-assistant-homedir", "node-red-config", "influxdb-influxdb2",
]
# Existing storage Secrets must already contain every other identity. Never
# silently regenerate a lost key when extending one of these sets.
ADDITIONS = {
    "volsync-home": {"volsync-home-assistant-homedir", "volsync-node-red-config", "volsync-influxdb-influxdb2"},
    "volsync-family": {"family-ai-gezinsdienst", "family-ai-family-cloud-digest-state",
                       "family-ai-hermes-cloud-spend-shared", "family-ai-hermes-profiel-cloud-spend-3"},
}
# Sets whose Job reads Secret minio-iam-keys-<set> directly, without an ExternalSecret. Flux runs them itself
# (kubernetes/main/apps/storage/minio-iam-rest), except volsync-mypka: run.sh, with the Secret staged for the run.
GITOPS_SETS = {"volsync-photos", "volsync-family", "cnpg", "mirror", "mac-mini", "volsync-mypka", "volsync-desktop", "volsync-home"}
# postgres16 alone: the backup-infra set also holds the mirror and Mini identities, which this run must not touch.
# It reads the CNPG_PG16 keys of the backup-infra key file.
# mirror: the offsite mirror alone, MIRROR_RO keys of the same file.
KEYS_FROM = {"cnpg": "backup-infra", "mirror": "backup-infra", "mac-mini": "backup-infra"}
# Baseline denial probes shared with completed, immutable Mini and desktop Jobs.
ALL_BUCKETS = ["cnpg-backups", "volsync", "mac-mini-backups", "thanos",
               "forge-backups", "forge-volsync", "family-ai-volsync"]
# Extend the denial probes for the updated sets without rerunning unrelated root Jobs.
PROBE_BUCKETS = ALL_BUCKETS + [MYPKA_BUCKET]
MIRROR_BUCKETS = ["cnpg-backups", "volsync"]


def pfx(name):
    return name.upper().replace("-", "_")


def prefix_rw(bucket, prefix):
    """RW on bucket/prefix/* only. Delete is needed: restic removes its lock
    objects every run and forget/prune (pruneIntervalDays 7) removes packs;
    barman retention (7d) removes old base backups and WALs.
    Not granted: versions, bucket config, policy, lifecycle, admin."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetBucketLocation"],
             "Resource": [f"arn:aws:s3:::{bucket}"]},
            {"Effect": "Allow", "Action": ["s3:ListBucket"],  # no ListBucketMultipartUploads: MinIO rejects the s3:prefix condition on it
             "Resource": [f"arn:aws:s3:::{bucket}"],
             "Condition": {"StringLike": {"s3:prefix": [f"{prefix}/*"]}}},  # "esphome/*", never the bare name: no prefix bleed into e.g. "esphome-x/"
            {"Effect": "Allow",
             "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                        "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
             "Resource": [f"arn:aws:s3:::{bucket}/{prefix}/*"]},
        ],
    }


def prefix_rw_b(bucket, prefix):
    """Variant B of the design: as prefix_rw, but ListBucket on the bucket has no
    condition. MinIO authorises HeadBucket (barman calls it) only that way.
    Object NAMES in the whole bucket become visible; read, write and delete
    stay limited to <prefix>/*."""
    doc = prefix_rw(bucket, prefix)
    del doc["Statement"][1]["Condition"]
    return doc


def bucket_rw(bucket):
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow",
             "Action": ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"],
             "Resource": [f"arn:aws:s3:::{bucket}"]},
            {"Effect": "Allow",
             "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                        "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
             "Resource": [f"arn:aws:s3:::{bucket}/*"]},
        ],
    }


def buckets_ro(buckets):
    return {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetBucketLocation", "s3:ListBucket"],
             "Resource": [f"arn:aws:s3:::{b}" for b in buckets]},
            {"Effect": "Allow", "Action": ["s3:GetObject"],
             "Resource": [f"arn:aws:s3:::{b}/*" for b in buckets]},
        ],
    }


# identity: access key (== 1Password item name without "minio-"), policy,
# bucket (pre-created by iam-apply.sh as root), env prefix, verify mode,
# own target, foreign targets for the AccessDenied proof.
def identities():
    out = []
    for app in VOLSYNC_APPS + THREAD_APPS + MYPKA_APPS + DESKTOP_APPS + HOME_APPS:
        local = app in MYPKA_LOCAL_APPS
        bucket = MYPKA_BUCKET if local else "volsync"
        peers = MYPKA_LOCAL_APPS if local else VOLSYNC_APPS
        others = [a for a in peers if a != app]
        probes = PROBE_BUCKETS if local or app in HOME_APPS else ALL_BUCKETS
        out.append(dict(
            ak=f"volsync-{app}", policy=f"volsync-{app}-rw", doc=prefix_rw(bucket, app),
            bucket=bucket, pfx=f"VS_{pfx(app)}", mode="restic+rw",
            own=f"{bucket}/{app}",
            foreign=[f"{bucket}/{o}" for o in others[:2]] + [bucket]
            + [b for b in probes if b != bucket]))
    out.append(dict(
        ak="volsync-immich-db", policy="volsync-immich-db-rw", doc=prefix_rw("volsync", "immich-db"),
        bucket="volsync", pfx="VS_IMMICH_DB", mode="restic+rw", own="volsync/immich-db",
        foreign=[f"volsync/{o}" for o in VOLSYNC_APPS[:2]] + ["volsync"]
        + [b for b in ALL_BUCKETS if b != "volsync"]))
    for app in FAMILY_APPS:
        others = [a for a in FAMILY_APPS if a != app]
        out.append(dict(
            ak=f"family-ai-{app}", policy=f"family-ai-{app}-rw",
            doc=prefix_rw("family-ai-volsync", app), bucket="family-ai-volsync", pfx=f"FA_{pfx(app)}",
            mode="restic+rw", own=f"family-ai-volsync/{app}",
            foreign=[f"family-ai-volsync/{o}" for o in others[:2]] + ["family-ai-volsync"]
            + [b for b in PROBE_BUCKETS if b != "family-ai-volsync"]))
    out.append(dict(
        ak="cnpg-postgres16", policy="cnpg-postgres16-rw", doc=prefix_rw_b("cnpg-backups", "postgres16"),
        bucket="cnpg-backups", pfx="CNPG_PG16", mode="rw+barman", own="cnpg-backups/postgres16",
        foreign=[b for b in ALL_BUCKETS if b != "cnpg-backups"]))
    out.append(dict(
        ak="offsite-mirror-ro", policy="offsite-mirror-ro", doc=buckets_ro(MIRROR_BUCKETS),
        bucket="volsync", pfx="MIRROR_RO", mode="ro", own=",".join(MIRROR_BUCKETS),
        foreign=[b for b in PROBE_BUCKETS if b not in MIRROR_BUCKETS]))
    out.append(dict(
        ak="mac-mini-backup", policy="mac-mini-backups-rw", doc=bucket_rw("mac-mini-backups"),
        bucket="mac-mini-backups", pfx="MAC_MINI", mode="rw", own="mac-mini-backups",
        foreign=[b for b in ALL_BUCKETS if b != "mac-mini-backups"]))
    return {i["ak"]: i for i in out}


SETS = {
    "volsync-canary": ["volsync-esphome"],
    "volsync-apps": [f"volsync-{a}" for a in VOLSYNC_APPS[1:]],
    "volsync-thread": [f"volsync-{a}" for a in THREAD_APPS],
    "volsync-photos": ["volsync-immich-db"],
    "volsync-mypka": [f"volsync-{a}" for a in MYPKA_APPS],
    "volsync-desktop": [f"volsync-{a}" for a in DESKTOP_APPS],
    "volsync-home": [f"volsync-{a}" for a in HOME_APPS],
    "volsync-family": [f"family-ai-{a}" for a in FAMILY_APPS],
    "backup-infra": ["cnpg-postgres16", "offsite-mirror-ro", "mac-mini-backup"],
    "cnpg": ["cnpg-postgres16"],
    "mirror": ["offsite-mirror-ro"],
    "mac-mini": ["mac-mini-backup"],
}


def y(s):
    return json.dumps(s)


def render_set(name, ids):
    d = ROOT / "sets" / name
    d.mkdir(parents=True, exist_ok=True)
    job = f"minio-iam-{name}"
    # kustomization
    files = ["../../iam-apply.sh", "../../iam-verify.sh", "../../iam-verify-ro.sh",
             "../../restic-check.sh", "../../each.sh", "../../barman-check.sh"] + [f"../../policies/{i['policy']}.json" for i in ids]
    if name in {"volsync-home", "volsync-family"}:
        instructions = "# Managed by Flux through storage/minio-iam-rest. See disaster-recovery.md §A.5a.\n"
    elif name == "volsync-mypka":
        instructions = "# Stage with keys-mypka.sh before run.sh and unstage afterwards. See disaster-recovery.md §A.5a.\n"
    else:
        instructions = (
            "# NOT under kubernetes/main: Flux never applies it. Run with\n"
            f"#   IAM_SET={name} hack/minio-iam/run.sh apply <evidence-file>\n"
            "# (needs kubectl kustomize --load-restrictor LoadRestrictionsNone; run.sh sets it).\n")
    (d / "kustomization.yaml").write_text(
        "# yaml-language-server: $schema=https://json.schemastore.org/kustomization\n"
        f"# GENERATED by ../gen.py - do not edit. One-shot MinIO IAM set '{name}'.\n"
        + instructions
        + "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: storage\n"
        f"labels:\n  - pairs:\n      app.kubernetes.io/name: {job}\n      app.kubernetes.io/part-of: minio-iam\n"
        "    includeSelectors: false\n"
        "resources:\n" + ("" if name in GITOPS_SETS else "  - ./externalsecret.yaml\n") + "  - ./job.yaml\n"
        f"configMapGenerator:\n  - name: {job}-scripts\n    files:\n"
        + "".join(f"      - {f}\n" for f in files)
        + "generatorOptions:\n  disableNameSuffixHash: true\n"
        # The scripts hold shell ${...}: Flux must not substitute them.
        + ("  annotations:\n    kustomize.toolkit.fluxcd.io/substitute: disabled\n" if name in GITOPS_SETS else ""))
    # externalsecret
    es = [
        "---",
        f"# GENERATED by ../gen.py. Scoped identities of set '{name}'. Values live ONLY in",
        "# 1Password (vault home-infra), created by Sander with keys-to-1password.sh.",
        "# Root is NOT pulled here: the Job reads it key by key from storage/minio-secret.",
        "# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/external-secrets.io/externalsecret_v1.json",
        "apiVersion: external-secrets.io/v1", "kind: ExternalSecret", f"metadata:\n  name: {job}",
        "spec:", "  refreshInterval: 1h",
        "  secretStoreRef:\n    kind: ClusterSecretStore\n    name: onepassword-connect",
        f"  target:\n    name: {job}\n    creationPolicy: Owner\n    deletionPolicy: Delete",
        "  data:",
    ]
    for i in ids:
        for f in ("ACCESS_KEY", "SECRET_KEY"):
            es.append(f"    - secretKey: {i['pfx']}_{f}\n      remoteRef: {{key: minio-{i['ak']}, property: {f}}}")
    if name not in GITOPS_SETS:  # GitOps sets read the Secret directly
        (d / "externalsecret.yaml").write_text("\n".join(es) + "\n")
    # job
    ident = " ".join(f"{i['policy']}:{i['bucket']}:{i['pfx']}:{i['ak']}" for i in ids)
    restic_ids = " ".join(f"{i['pfx']}|{i['own']}" for i in ids if i["mode"].startswith("restic"))
    verify_ids = " ".join(f"{i['pfx']}|{'ro' if i['mode']=='ro' else 'rw'}|{i['own']}|{','.join(i['foreign'])}" for i in ids)
    env_ids = []
    for i in ids:
        for f in ("ACCESS_KEY", "SECRET_KEY"):
            env_ids.append(f"            - name: {i['pfx']}_{f}\n"
                           f"              valueFrom: {{secretKeyRef: {{name: {job}, key: {i['pfx']}_{f}}}}}")
    env_ids = "\n".join(env_ids)
    common_env = ("            - {name: HOME, value: /tmp}\n            - {name: TMPDIR, value: /tmp}\n"
                  "            - {name: MINIO_ENDPOINT, value: \"http://minio.storage.svc.cluster.local:9000\"}")
    barman_block = ""
    for i in ids:
        if "barman" not in i["mode"]:
            continue
        bucket, prefix = i["own"].split("/", 1)
        barman_block += f"""
        - name: barman-check
          # barman-cloud from the CNPG operand image, scoped key only, read-only
          # (Argus B3: HeadBucket vs the prefix-conditioned ListBucket).
          image: {CNPG_PG}
          command: ["/bin/bash", "/iam/barman-check.sh"]
          env:
{common_env}
            - {{name: BARMAN_DEST, value: "s3://{bucket}/{prefix}"}}
            - {{name: BARMAN_SERVER, value: "{prefix}"}}
            - name: AWS_ACCESS_KEY_ID
              valueFrom: {{secretKeyRef: {{name: {job}, key: {i['pfx']}_ACCESS_KEY}}}}
            - name: AWS_SECRET_ACCESS_KEY
              valueFrom: {{secretKeyRef: {{name: {job}, key: {i['pfx']}_SECRET_KEY}}}}
          volumeMounts:
            - {{name: iam, mountPath: /iam, readOnly: true}}
            - {{name: tmp, mountPath: /tmp}}
          securityContext: *csc
          resources:
            requests: {{cpu: 50m, memory: 128Mi}}
            limits: {{memory: 512Mi}}
"""
    restic_block = ""
    if restic_ids:
        restic_block = f"""
        - name: restic-check
          # Same image + digest as the VolSync mover. Scoped creds only.
          image: {VOLSYNC}
          command: ["/bin/bash", "/iam/each.sh", "restic"]
          env:
{common_env}
            - {{name: IDS, value: {y(restic_ids)}}}
{env_ids}
          volumeMounts: &mounts
            - {{name: iam, mountPath: /iam, readOnly: true}}
            - {{name: tmp, mountPath: /tmp}}
          securityContext: *csc
          resources:
            requests: {{cpu: 100m, memory: 128Mi}}
            limits: {{memory: 512Mi}}
"""
    mounts = " *mounts" if restic_ids else "\n            - {name: iam, mountPath: /iam, readOnly: true}\n            - {name: tmp, mountPath: /tmp}"
    canary = [b for i in ids if i["mode"] == "ro" for b in i["own"].split(",")]
    canary_env = f'\n            - {{name: CANARY_BUCKETS, value: {y(" ".join(canary))}}}' if canary else ""
    job_yaml = f"""---
# GENERATED by ../gen.py - do not edit. One-shot: set '{name}'.
#   init 1  iam-apply     ROOT. policies, users, attach, post-check. The ONLY
#                         container with root (key by key, never envFrom).
#   init 2  restic-check  scoped creds only; VolSync's own restic replays the
#                         mover sequence in <own>/_iam-verify/ (volsync sets only).
#   main    verify        scoped creds only; positive on own target, 403 on
#                         another app's prefix, the bucket root, every other
#                         bucket, the admin API and mb.
# yaml-language-server: $schema=https://kubernetes-schemas.pages.dev/batch/job_v1.json
apiVersion: batch/v1
kind: Job
metadata:
  name: {job}
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 1800
  ttlSecondsAfterFinished: 600
  template:
    metadata:
      labels:
        app.kubernetes.io/name: {job}
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 65534
        runAsGroup: 65534
        fsGroup: 65534
        seccompProfile: {{type: RuntimeDefault}}
      volumes:
        - name: iam
          configMap:
            name: {job}-scripts
            defaultMode: 0555
        - name: tmp
          emptyDir:
            sizeLimit: 2Gi
        - name: tmp-root
          emptyDir:
            medium: Memory
            sizeLimit: 16Mi
      initContainers:
        - name: iam-apply
          image: {MC}
          command: ["/bin/bash", "/iam/iam-apply.sh", "apply"]
          env:
{common_env}
            - {{name: POLICY_DIR, value: /iam}}
            - {{name: MC_CONFIG_DIR, value: /tmp/mc-apply}}
            - {{name: IDENTITIES, value: {y(ident)}}}
            - {{name: RB_IF_EMPTY, value: ""}}{canary_env}
            - name: MINIO_ROOT_USER
              valueFrom: {{secretKeyRef: {{name: minio-secret, key: MINIO_ROOT_USER}}}}
            - name: MINIO_ROOT_PASSWORD
              valueFrom: {{secretKeyRef: {{name: minio-secret, key: MINIO_ROOT_PASSWORD}}}}
{env_ids}
          volumeMounts:
            - {{name: iam, mountPath: /iam, readOnly: true}}
            - {{name: tmp-root, mountPath: /tmp}}
          securityContext: &csc
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities: {{drop: ["ALL"]}}
          resources:
            requests: {{cpu: 50m, memory: 64Mi}}
            limits: {{memory: 256Mi}}
{restic_block}{barman_block}
      containers:
        - name: verify
          image: {MC}
          command: ["/bin/bash", "/iam/each.sh", "verify"]
          env:
{common_env}
            - {{name: IDS, value: {y(verify_ids)}}}
{env_ids}
          volumeMounts:{mounts}
          securityContext: *csc
          resources:
            requests: {{cpu: 50m, memory: 64Mi}}
            limits: {{memory: 256Mi}}
"""
    if name in GITOPS_SETS:
        # Keys straight from the SOPS Secret. No ttl: Flux would recreate the Job and run root again.
        job_yaml = job_yaml.replace(f"secretKeyRef: {{name: {job}, ", f"secretKeyRef: {{name: minio-iam-keys-{KEYS_FROM.get(name, name)}, ")
        job_yaml = job_yaml.replace("  ttlSecondsAfterFinished: 600\n", "")
    if name in {"volsync-home", "volsync-family", "volsync-mypka"}:
        # Never reset an existing MinIO password when adding identities.
        job_yaml = job_yaml.replace("            - {name: POLICY_DIR",
                                    '            - {name: PRESERVE_USERS, value: "true"}\n            - {name: POLICY_DIR')
    if name in {"volsync-home", "volsync-family", "cnpg"}:
        # The pod template of a completed Flux Job is immutable.
        job_yaml = job_yaml.replace(f"metadata:\n  name: {job}\n",
                                    f"metadata:\n  name: {job}\n  annotations:\n"
                                    "    kustomize.toolkit.fluxcd.io/force: enabled\n", 1)
    if name == "cnpg":
        job_yaml = job_yaml.replace(f"        app.kubernetes.io/name: {job}\n",
                                    f"        app.kubernetes.io/name: {job}\n      annotations:\n"
                                    "        revision: \"variant-b\"\n", 1)
    (d / "job.yaml").write_text(job_yaml)


def main():
    ids = identities()
    for i in ids.values():
        (ROOT / "policies" / f"{i['policy']}.json").write_text(json.dumps(i["doc"], indent=2) + "\n")
    for name, aks in SETS.items():
        render_set(name, [ids[a] for a in aks])
    print("items Sander creates (keys-to-1password.sh):")
    for name, aks in SETS.items():
        if name == "volsync-mypka":
            print("  volsync-mypka (keys-mypka.sh):", *(f"{app}-backup" for app in MYPKA_APPS))
            continue
        if name == "volsync-family":
            print("  volsync-family: keys-to-sops.sh volsync-family")
            continue
        if name == "volsync-home":
            print("  volsync-home: minio-volsync-home (keys-volsync-home.sh extend for existing SOPS)")
            continue
        print(f"  {name}: " + " ".join(f"minio-{a}" for a in aks))


if __name__ == "__main__":
    main()
