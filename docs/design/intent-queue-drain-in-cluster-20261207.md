# Intent queue: drain in the cluster

Card tsk-2026-09-22-006 (wq-212). Author Daedalus, 2026-12-07. Status: **proposed, waiting on Argus**.
Implements the team's choice of 2026-11-02 and 2026-11-08 ("drain in the cluster, key as Secret, no key under uid 501").

## Context

**What the queue is.** Every action the owner takes on the task board becomes one *intent*: a markdown file with YAML
frontmatter (`intent_id, ts, actor, surface, verb, task, ref, value, idempotency_key`). The file name is the id
(`int-YYYYMMDD-HHMMSS-<6 hex>.md`). Voice intents have an audio file next to them. Verbs are a closed list. The code is in
`~/Code/pka-wires/task-board` (`intents.py`, `vault_core.py`). There are three queues:

| Queue | Written by | Where |
|---|---|---|
| local app | `/app` on the MacBook | `<vault>/Team Knowledge/intents/pending/` |
| Mini app | `bord-sync` on the Mini | `~/.local/state/pka-bord/intents` |
| **Vikunja** | CronJob `vikunja/vikunja-sync` (every 5 min, deterministic ids) | Forgejo `mypka/vikunja-intents` |

**Today's drain.** `bin/bord-drain --forge` on the MacBook (route (a)) pulls the forge queue and applies each intent to the
vault (`intents.apply_all`). Each result is written to the ledger `Team Knowledge/intents/{applied,rejected}/YYYY/MM/<id>.md`.
Applied files are deleted from the queue, and that deletion is pushed. The push is the only reason the drain needs a
**write** key. On 2026-11-02 Atlas refused that write key on the Mini: myPKA shares uid 501, so it would have the key
too (handoff `2026-11-02/124330`).

**The gap.** The queue is only drained when the owner has a MacBook session. Nobody can see its depth or age, and no alert
fires if it gets stuck.

## Constraints

- **The cluster never writes the vault.** That would undo the 2026-10-12 myPKA containment. Applying an intent to the
  vault therefore stays where the vault lives. "Drain in the cluster" means the cluster becomes the queue's
  **custodian**: it validates, acknowledges, dead-letters and measures. Larry or the owner stays the **applier**.
- The cluster can already see the ledger. Since Argus `1816d62`, the vault projection (`mypka/vault-tasks`) carries ledger
  **names** as empty blobs (`vault_projection.py` `LEDGER_RE`). The names are enough to acknowledge. The contents are not
  there, so they cannot be compared.
- House, not lab: the drain goes in vdhinfra, namespace `vikunja`, next to `vikunja-sync`. Nothing under `ops/`,
  `docs/` or `/web/` may be a Flux input (`.sourceignore`). The drain reads no change log.
- Vendor images only: `python:3.13.15-bookworm` pinned by digest, the same image as `vikunja-sync`. The code comes in a
  ConfigMap, copied from task-board at a pinned commit.
- Logs and metrics hold counts and intent ids only. They never hold text, task titles or audio. Loki is readable across
  the cluster.

## Options

1. **Drain stage inside `vikunja-sync`.** No new workload and no new key. But a drain bug then stops the sync, and
   neither can be suspended alone. About 4 hours.
2. **Separate CronJob `intent-drain` with its own ExternalSecret, reading the existing `vikunja-sync` keys.** No new
   privilege anywhere: same keys, same repos, a narrower network policy, and the owner has nothing to do. About 8 hours.
   **Recommended.**
3. **Option 2 with two new deploy keys in their own 1Password item.** It can be revoked alone and shows up separately in
   Forgejo's logs. The owner has to run `make-deploy-keys.sh` and add the keys in Forgejo. About 8 hours plus an owner
   step.

Metrics: **CronJob + JSON summary line + Loki** (chosen). The key only exists for the length of a run, and this is the
same pattern Argus already approved for `vikunja-sync`. The alternative was a Deployment with `/metrics` and a
ServiceMonitor. That gives real Prometheus gauges, but the key stays in RAM all the time and the policy needs a
Prometheus ingress rule.

## Decision

Option 2, as a CronJob, every 5 min, offset from the sync (`2-59/5`).

**What one run does:**

1. Clone `vikunja-intents` (write) and `vault-tasks` (read, depth 1).
2. For each top-level file in the queue:
   - **Ack** when its id is in the ledger names: `git mv` to `acked/YYYY/MM/`.
   - **Duplicate**: an id that comes back while it is already in `acked/` is deleted if the bytes are identical.
   - **Conflict**: an id that comes back with different bytes goes to `dead-letter/`.
   - **Dead letter** for anything invalid: a name outside the regex, frontmatter that fails `vault_core` validation, a
     size over `MAX_TEXT`/`MAX_AUDIO`, a symlink, or orphan audio. The file is moved to `dead-letter/YYYY/MM/` with a
     `<id>.reason` that names one cause from a closed list.
   - Anything else stays pending and is counted.
3. **Invariant check before the push.** Every removed path's stem must be in the ledger or in `acked/`. No pending,
   unledgered file may change. If the check fails: no push, exit 3.
4. Commit and push, with up to 3 rounds of `pull --rebase`. The sync only adds files and the drain only moves them, so
   their paths do not collide.
5. Purge `acked/` entries older than 14 days. Nothing is lost: git history keeps them, and the vault ledger is the record.
6. Print one JSON summary line.

`apply_all` only globs top-level `int-*.md`, so the applier never sees `acked/` or `dead-letter/`. The applier side then
needs **read only**. Task-board gets a `--forge-readonly` mode that applies without pushing (Larry's part).

**Idempotency and at-most-once.** Application is at-most-once per `intent_id`, and the vault ledger enforces it (existing
`duplicate`/`conflict` logic). The drain is idempotent: an ack is a move by name, so a second run finds nothing to do.
`concurrencyPolicy: Forbid` and `backoffLimit: 0` apply; the next run is the retry. The drain never deletes an intent
that has not been applied. It can only be late, and only by projection lag (at most 10 min) plus the schedule.

**Kubernetes objects** (`kubernetes/main/apps/vikunja/intent-drain/`):

- **`install.yaml`.** `dependsOn` `vikunja-network-policies`, `external-secrets-stores` and `vikunja-sync`, with
  `wait: true`.
- **ServiceAccount `intent-drain`.** `automountServiceAccountToken: false` and **no Role or RoleBinding**: the drain
  never calls the API.
- **Pod.** runAsNonRoot 65534, a read-only root filesystem, all capabilities dropped, seccomp RuntimeDefault, the keys
  copied to a tmpfs, and the `known_hosts` pin with `HostKeyAlias=forgejo-ssh`, as in `run.sh`.
- **CiliumNetworkPolicy `intent-drain`.** It sits on top of the namespace `default-deny`. Egress is allowed only to the
  Forgejo pod on 2222 and to kube-dns 53 with `matchName: forgejo-ssh.devtools.svc.cluster.local`. Ingress: none.
  Unlike the sync, there is no Vikunja API egress.
- **ExternalSecret `intent-drain`.** From `ClusterSecretStore onepassword-connect`, item **`vikunja-sync`**, vault
  `home-infra`, fields `vault_tasks_key` and `intents_key` **only**. It does not take the token or `config_json`. It
  keeps the same `ESO_GUARD_REFUSED_TO_RENDER` OpenSSH-prefix guards.

**Failure and alerts.** These are Loki ruler rules in `observability/loki/app/loki-rules.yaml` plus kube-state-metrics
rules. Labels: `severity: warning`, `component: intent-queue`. Add `intent-queue` to the team route regex in
`alertmanager-secret.yaml`: `ntfy-team-day` (p3) 07–23, and `ntfy-team-night` (p1, silent) 23–07, per AGR-074.

- `IntentDrainStale`: no successful Job for 30 min while not suspended.
- `IntentDrainFailing`: 3 failed Jobs in a row. Exit 3 (invariant) is named in the description.
- `IntentQueueDeadLetter`: `dead_lettered_total` rose (a 10 min window, shorter than the run interval, per the
  `last_over_time` note).
- `IntentQueueOld`: oldest pending older than 26 h. The drain is not at fault here; it means the applier is not running.

**Dashboard.** Grafana `intent-queue.json` via the `grafana_dashboard` configMapGenerator, using a Loki
`| json | unwrap` on the summary line plus kube-state-metrics.

Panels:
- pending depth by verb and by surface;
- oldest pending age;
- acked per run;
- ack lag (ack time minus the intent's `ts`);
- dead letters by cause;
- conflicts;
- last successful drain and sync;
- Job failures.

Summary fields: `pending, pending_by_verb, pending_by_surface, oldest_pending_s, acked, duplicates, conflicts,
dead_lettered, dead_lettered_by_cause, ack_lag_s_max, purged, dry_run, exit`.

## Plan

1. **Larry's team (task-board).** Write `intent_drain.py` and its tests: the invariant, conflict detection, dead-letter
   causes, and push retry. Add the `--forge-readonly` applier mode.
2. **platform.** Commit the manifests above. The code ConfigMap is copied at a pinned task-board sha. Ship with
   `DRY_RUN=1`.
3. **platform.** Add the Loki and Prometheus rules, the alert route and the dashboard.
4. **Atlas.** Run the canary (below), then switch the applier to read-only and retire the write path on the MacBook.

## Validation plan

Everything synthetic. No real intent content is read or matched, and no family messages.

- **Static checks.** `just lint`, `just validate` and `flux-local` build. Unit tests for every dead-letter cause and for
  the invariant: a hand-made diff that deletes an unledgered id must exit 3.
- **Policy, negative.** From a debug pod with the drain's labels:
  - Forgejo 2222 must open;
  - `vikunja:3456`, `1.1.1.1:443` and the kube-apiserver must time out;
  - `/var/run/secrets/kubernetes.io` must be absent;
  - `kubectl auth can-i --list --as=system:serviceaccount:vikunja:intent-drain` must show defaults only.
- **Snapshot.** Tag `pre-intent-drain-20261209` on `vikunja-intents` before the first live push.
- **Dry run, 24 h.** The planned ack set must equal the ledger names ∩ queue at the same time, cross-checked by
  `bord-drain --forge --dry-run` on the MacBook. There must be 0 dead letters on real data, or each one must be explained
  by cause.
- **Canary.**
  - `MAX_ACK=1` for 3 runs, then 10 for 6 runs, then unlimited.
  - After each run a check Job asserts that no unledgered pending id disappeared from the queue between before and
    after, and that every `acked/` file's stem is a ledger name.
- **End to end.**
  - Inject a synthetic `comment` intent on a non-existent `tsk-canary-*`. The applier rejects it as
    `taak-niet-gevonden`, the ledger name is projected, and the drain acks it within 20 min.
  - Inject a malformed name. It lands in `dead-letter/`, and `IntentQueueDeadLetter` reaches ntfy-team-day (a daytime
    test).
- **Automatic rollback.** If the check Job fails, the watcher commits `suspend: true` (git revert of the enable commit)
  and runs `flux reconcile`. It then reverts the drain's commits on `vikunja-intents` back to the tag. Verify by reading
  back `kubectl get cronjob intent-drain -o jsonpath='{.spec.suspend}'` from main.

## Rollback

1. Suspend the CronJob in git.
2. `git revert` the drain commits on `vikunja-intents`. Everything is git, so nothing is irreversible.
3. The applier goes back to `bord-drain --forge` with push on the MacBook (route (a)).

The vault, the projection and the sync are untouched throughout.

## For Argus to judge

1. Using the `vikunja-sync` keys in a second workload (option 2) instead of their own keys (option 3).
2. Acks based on ledger names only. The cluster cannot compare contents on the first ack. Is the mitigation enough:
   `acked/` kept 14 days plus byte comparison of ids that come back?
3. The CNP egress set, and that there is no ingress and no RBAC.
4. The invariant check as the only guard against data loss before the push. Should a second, independent check sit in
   the canary Job?
5. The log fields: is an intent id in Loki acceptable (ids carry a timestamp, not content)?
6. The applier's read path (open decision 1): a read-only key under uid 501 gives myPKA read access to the owner's taps.
7. Purging `acked/` after 14 days. Retention of the owner's data is in git history only.

## Open decisions

1. **The applier's read path.** Option (a): a read-only deploy key for `vikunja-intents` on the Mini, so it runs without
   the laptop. Option (b): it stays MacBook-only (route (a)). This is the owner's choice after Argus.
2. **Keys.** Reuse `vikunja-sync` (option 2, no owner step) or own keys (option 3, the owner runs `make-deploy-keys.sh`).
3. **Scope.** This covers the Vikunja forge queue only. The Mini app queue (`bord-sync`) still needs the applier to pull
   over SSH. Should that queue also move to a forge repo the drain can look after?

— Daedalus
