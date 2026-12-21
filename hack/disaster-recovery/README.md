# Disaster Recovery Scripts

Read `docs/runbooks/disaster-recovery.md` first. The revised scripts were
tested with mocks only and have not run against a cluster.

Use `DR_DRY_RUN=1` with either VolSync restore script to preview the plan and
destination. Replacing a claim destroys its contents. `FORCE=1` skips prompts.
Verify the snapshot before restoring and check the files afterwards.

## Script index

| Script | Phase | What it does |
|---|---|---|
| `00-prereqs.sh` | Pre-flight | Verifies the age key, sops, kubectl, mc, and cluster reachability |
| `15-pause-stateful.sh` | After bootstrap | Suspends Flux KSes for postgres16 and all 19 VolSync sources so they don't start with empty data |
| `20-restore-postgres.sh` | Data recovery | Recovers postgres16 from barman. Supports `--pitr` for point-in-time recovery |
| `30-restore-volsync-app.sh` | Data recovery | Restores ONE VolSync app's PVC from MinIO. Pass app name as arg |
| `30-restore-volsync-all.sh` | Data recovery | Restores 18 claims, skipping immich-db for manual CNPG recovery |
| `restic-list.sh <app>` | Inspection | Lists latest snapshots in a temporary pod in the app namespace |
| `90-verify.sh` | Post-recovery | Checks cluster health and PVC binding |
| `95-resume-backups.sh` | Post-recovery | Triggers postgres16 and existing VolSync sources |

VolSync scripts take the ReplicationSource name from `lib.sh`. They render
settings from Git and use the live PVC size when available. Only postgres16
uses a static template in `recovery-templates/`.

## Required CLI tools

- `kubectl` (1.35+)
- `flux` (Flux v2 CLI)
- `yq` (mikefarah v4)
- `sops`
- `age`
- `mise` (provides everything via `.mise.toml`)

Install all of them with `mise install` from the repo root.

## Required env

```bash
export KUBECONFIG=/path/to/recovered/kubeconfig
export SOPS_AGE_KEY_FILE=~/Code/homelab-migration/config/age.key
```

## Usage examples

```bash
# Full DR after total loss
./00-prereqs.sh
just main bootstrap            # standard bootstrap
./15-pause-stateful.sh         # IMMEDIATELY after bootstrap
./20-restore-postgres.sh
./30-restore-volsync-all.sh
./90-verify.sh
./95-resume-backups.sh

# Just restore one VolSync app (e.g. zwave got nuked)
./30-restore-volsync-app.sh zwave-js-ui

# Postgres point-in-time recovery
./20-restore-postgres.sh --pitr "2026-04-07 14:00:00+02"
```

## Limits

See §C of the runbook if the cluster, MinIO or 1Password is unavailable.
