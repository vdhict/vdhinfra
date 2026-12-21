# Design: Renovate post-merge guard (tsk-2026-11-20-933, Argus C3/C4). CHECK WRITTEN, GUARD NOT LIVE

Status 2026-12-21: **nothing guards a merge yet, so nothing automerges.** Since 2026-12-21 Renovate only opens PRs
(last packageRule in `.renovaterc.json5`).

| Part | State |
|---|---|
| The check (requirements 1 and 2): which apps did a merge touch, are they Ready at that commit, workloads, home canary | Written, unit tested with a fake cluster. **Never run against the live cluster.** |
| CronJob, read-only RBAC, network policy | Committed, not referenced by any kustomization and `suspend: true`: not in the cluster |
| Start it after each Renovate merge | Not built |
| Revert, re-check and alert (requirement 3) | Not built |
| VolSync snapshot before a minor bump of a stateful app (requirement 4) | Not built |
| Change-log line per action (requirement 6) | Not built |

The team decision of 2026-12-11 (automerge patch, minor and digest for all apps) waits for all of these.

## Slice 1: the check

`kubernetes/main/apps/renovate/postmerge-check/app/postmerge_check.py`, tests in
`hack/ops/renovate/tests/test_postmerge_check.py` (run by hand, pr-checks does not run them yet).

```
postmerge_check.py --sha <merge commit> --list     # offline: which Kustomizations does this merge touch
postmerge_check.py --pr <number>                   # the check, 15 minutes at most
```

- **Verdict:** `ok` (exit 0), `not_ok` (1, measured and wrong) or `not_measured` (2). An unreachable API, a canary
  without data, a changed file that no Kustomization renders and a crash are all `not_measured`, never `ok`.
- **Touched:** follows the `kustomization.yaml` references from the Flux sync down, in the tree before and after the
  merge. A shared component therefore hits every app that uses it, and a change in `kubernetes/main/cluster` hits all.
- **At that revision:** Flux follows `deploy`, so the applied commit may be newer than the merge; it has to contain it.
  A new chart tag changes the OCIRepository and not the HelmRelease, so the chart digests are compared too.
- **Stable:** everything has to stay good for 3 minutes, then the canary is asked: Home Assistant scrape up, Zigbee
  devices publishing, Flux source Ready.
- **Not proven by it:** a CronJob or Job that has not run yet (an app with only CronJobs gives `not_measured`);
  operator-run databases beyond their Kustomization's own health checks; an app that is up but broken inside, because
  there is no HTTP probe per app yet. A suspended app is listed as skipped.
  Also not proven (Argus review, 2026-12-21):
  - Pods that keep restarting are not visible: the check reads rollout counts, not restart counts, so a pod that is
    available between two crashes passes.
  - `skipped` (a suspended Kustomization or HelmRelease) is reported, not judged: the consumer of the verdict has to
    read the `skipped` list, because `ok` can be returned with some apps skipped.
  - The RBAC `list` on Deployments, StatefulSets and DaemonSets also shows their environment values to the
    ServiceAccount (a plain `get` or `list` returns the full pod template). The script prints none of it, but the
    permission is wider than the output.
- **Range, not head:** a branch name (`--sha origin/deploy`) is never `ok` on its own: its newest commit can be a log
  commit that sits on top of an earlier Renovate merge. It needs `--since <last checked sha>` or `--since-hours H`, and
  then the whole range is compared. The CronJob uses `--since-hours=30` (daily run, so overlapping windows and no
  stored state; a merge may be checked twice, never missed). An explicit merge sha or `--pr` keeps the first-parent rule.
  Without a known start the verdict is `not_measured`.
- **Settle** below 180 seconds is refused (`not_measured`): the two canary queries look back 3 minutes.

Before the CronJob is switched on:

1. Run the check by hand on a few past merges and compare with what is live. The label selectors of the two canary
   queries and `lastAttemptedRevisionDigest` come from the repo and the Flux API, not from a live reading.
2. Add the ServiceAccount to the Prometheus ingress list
   (`kubernetes/main/apps/observability/kube-prometheus-stack/app/networkpolicy.yaml`).
3. Prove in a pod that `/usr/bin/python3` in the cluster-health image has PyYAML.
4. Add `./postmerge-check/install.yaml` to `kubernetes/main/apps/renovate/kustomization.yaml` and drop `suspend`.

Release age: home-automation waits 2 days (AGR-126). Renovate can only enforce that where the registry gives a release
date; ghcr.io gives none, so for images from there, Home Assistant included, the age is **not** enforced
(`timestamp-optional` in `.renovaterc.json5`). That gap has to be closed before those images automerge.

## Problem

pr-checks proves a change renders and validates. It does not prove the workload still runs. main has no branch
protection and Flux applies main within minutes. HelmRelease remediation catches only a failed Helm upgrade. It
misses:
- plain kustomize workloads;
- an app that starts but is broken;
- a bump of a shared component (`kubernetes/main/components/**`, app-template), which reaches every app at once;
- an irreversible schema migration.

## Requirements (from Argus C4)

1. After every merge of a `renovate/` PR, check automatically within N minutes (N = 15).
2. The check covers:
   - every Flux Kustomization and HelmRelease that the merge touched is Ready=True at the merged revision;
   - the affected app's own probe answers (HTTP 2xx through the internal gateway, or the workload's readiness);
   - the home canary is green (the existing aiops/cluster-health probes: HA API, zigbee2mqtt, Flux).
3. On failure:
   - push `git revert <merge sha>` to main (or open a revert PR, see Open questions);
   - Flux applies the revert;
   - re-check;
   - send a silent night alert (ntfy p1 23:00–07:00, AGR-074), and a card by day.
4. Stateful apps: before Renovate merges a **minor** bump of an app with a VolSync ReplicationSource, a VolSync run
   is triggered and must report a successful `lastSyncTime` that is newer than the trigger. Otherwise the PR is not
   merged that night.
5. The guard holds no secret beyond what it needs:
   - its own narrowed token (contents:write on vdhinfra) for the revert;
   - read-only kube RBAC (Flux objects, pods), plus `patch` on ReplicationSources for the manual trigger.
6. One change-log line per guard action, written by the guard.

## Shape (proposal)

- **Trigger:** the existing Renovate CronJob, as a post-step after each run that merged something. Renovate
  reports merges in its JSON log (`msg: "PR automerged"`, with branch and PR number). A post-step container reads
  the merge shas from the GitHub API (PRs merged by the bot in the last run window) and starts the checks. No
  webhook and no extra always-on service.
- **Pre-merge VolSync (requirement 4):**
  - a label `needs-volsync` on minor PRs in stateful app paths, set by a packageRule `addLabels`;
  - Renovate keeps those PRs out of automerge (`automerge: false` via the same matcher);
  - a small guard Job, in the 01:00 window, runs VolSync for each labelled PR, waits for success, then merges the PR
    itself once all checks are green;
  - this keeps Renovate free of kube credentials.
- **Revert:** a `git revert --no-edit <sha>`, pushed with the guard's token. A revert never auto-reverts itself
  (loop guard: skip commits whose title starts with `Revert "`).
- **Widening:** once the guard has run for 7 nights with every check green, and its revert path has been proven
  once on a deliberate bad PR in a test namespace, the automerge rules widen to minor/all apps in one reviewed
  change. Held core (F4), data/client/secrets paths and the Argus C1 paths stay out.

## Open questions

- Revert as a direct push, or as a PR that the guard merges? A direct push is faster. A PR keeps pr-checks in the
  loop and fits Argus R1, a ruleset on main.
- A per-app probe map: derive it from HTTPRoutes and readiness, or keep an explicit list?

Review: one Argus review on this design before it is built (AGR-109, one review per new guard).
