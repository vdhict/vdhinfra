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
| `15-pause-stateful.sh` | After bootstrap | Suspends Flux, pauses existing sources and scales workloads to zero |
| `20-restore-postgres.sh` | Data recovery | Recovers postgres16 from barman. Supports `--pitr` for point-in-time recovery |
| `30-restore-volsync-app.sh` | Data recovery | Restores ONE VolSync app's PVC from MinIO. Pass app name as arg |
| `30-restore-volsync-all.sh` | Data recovery | Restores 30 of 48 claims. See §A.6 for 18 manual recoveries including tenant, retained, shared state and CNPG volumes |
| `restic-list.sh <app>` | Inspection | Lists all snapshots in a temporary pod in the app namespace |
| `90-verify.sh` | Post-recovery | Checks cluster health and PVC binding |
| `95-resume-backups.sh` | Post-recovery | Triggers a postgres16 backup, unpauses sources with marked claims, fails while any source is not on its schedule |

VolSync scripts take the ReplicationSource name from `lib.sh`. They render
settings from Git, check the repository path against the inventory and use
the live PVC size when available. Only postgres16
uses a static template in `recovery-templates/`.

## Required CLI tools

- `kubectl` (1.35+)
- `flux` (Flux v2 CLI)
- `yq` (mikefarah v4)
- `python3` (timestamp validation)
- `sops`
- `age`
- `mise` (provides everything via `.mise.toml`)

Install all of them with `mise install` from the repo root.

## Required env

```bash
export KUBECONFIG=/path/to/recovered/kubeconfig
export SOPS_AGE_KEY_FILE=~/Code/homelab-migration/config/age.key
```

## VolSync recovery

Azure receives only `cnpg-backups` and `volsync` nightly, excluding the
`immich-db` and `immich-pg` prefixes. The home set and `volsync/keukenbord`
are mirrored. The other eleven mypka sources use `mypka-volsync/<source>`.
That bucket, `family-ai-volsync` and `forge-volsync` stay in the house.
Their snapshots require surviving local data.

Pause first. Inspect all relevant repositories and choose a cutoff before
data loss or empty backups. Set `DR_RESTORE_AS_OF` to an RFC3339 timestamp
with a timezone such as Z or +02:00. Future times are rejected.

Keep `DR_STATE_DIR` (default `$HOME/.local/state/vdhinfra-dr`) across retries.
It stores positive replica counts and live PVC sizes. For missing claims
without saved sizes, verify the sizes in `lib.sh` before using
`DR_USE_TABLE_SIZE=1` on a fresh cluster.

`DR_NO_RESUME=1` replaces only the volume. Restore-all resumes each successful
group and finishes its workloads. Reruns finish claims marked
`dr.vdhinfra/restored` even with `FORCE=1`. Only `DR_REPLACE_RESTORED=1`
replaces them. Each successful rollout unpauses its source. Verify files
before step 95. Use `DR_UNPAUSE_ALL=1` only after checking every skipped claim.

## Usage examples

```bash
# Full DR after total loss
./00-prereqs.sh
just main bootstrap            # standard bootstrap
./15-pause-stateful.sh         # IMMEDIATELY after bootstrap
./20-restore-postgres.sh
./restic-list.sh zwave-js-ui   # inspect each repository
export DR_RESTORE_AS_OF='2025-01-02T03:04:05Z'  # replace with verified cutoff
DR_USE_TABLE_SIZE=1 ./30-restore-volsync-all.sh
./90-verify.sh
./95-resume-backups.sh

# Single app with a verified cutoff and known size
./restic-list.sh zwave-js-ui
./30-restore-volsync-app.sh zwave-js-ui

# Postgres point-in-time recovery
./20-restore-postgres.sh --pitr "2026-04-07 14:00:00+02"
```

## Limits

See §C of the runbook if the cluster, MinIO or 1Password is unavailable.
