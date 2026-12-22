# Design: Renovate post-merge guard (tsk-2026-11-20-933, Argus C3/C4). CHECK ON, REVERT NOT BUILT

Status 2026-12-22 (from the merge of this change): **the check reports, nothing reverts.** Renovate still only opens
PRs (last packageRule in `.renovaterc.json5`).

| Part | State |
|---|---|
| The check (requirements 1 and 2): which apps did a Renovate merge touch, are they Ready at that commit, workloads, home canary | On: CronJob `renovate/renovate-postmerge-check`, 02:00 and 05:00, Renovate merges of the last 30h |
| Alert on a failed check | `KubeJobFailed` (warning, team card) |
| Alert on no successful run for 36h, never one, missing or suspended | `prometheusrule.yaml` of the check |
| Within 15 minutes of each merge (requirement 1) | Not built: it runs on a schedule, so a daytime merge waits until the night |
| Revert, re-check and alert (requirement 3) | Will not be built (Argus, 2026-12-22): no write token in the cluster. A failure is reported and the day shift reverts |
| VolSync snapshot before a minor bump of a stateful app (requirement 4) | Not built |
| Change-log line per action (requirement 6) | Not built |

Proof on 2026-12-22, outside production, in the CronJob image with a snapshot of the live cluster behind a fake
`kubectl` and the live Prometheus and Loki queries (read only): merge `02184cb2` gave `ok`; the same snapshot with
the courseware Deployment at 0 available gave `not_ok`; with its HelmRelease stalled `not_ok` within seconds.

The team decision of 2026-12-11 (automerge patch, minor and digest for all apps) waits for all of these.

## Slice 1: the check

`kubernetes/main/apps/renovate/postmerge-check/app/postmerge_check.py`, tests in
`hack/ops/renovate/tests/test_postmerge_check.py` (run by pr-checks).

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
- **Not proven by it:** a CronJob version that has not run yet (see below), and a one-off Job;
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
  then the whole range is compared. The CronJob uses `--since-hours=30 --renovate-only` (overlapping windows, no
  stored state). `--renovate-only` checks what each Renovate merge commit touched, recognised by its title
  (`chore(container): ...` and the like); the team's other commits in the window are not judged. An explicit merge sha or `--pr` keeps the first-parent rule.
  Without a known start the verdict is `not_measured`.
- **Settle** below 180 seconds is refused (`not_measured`): the two canary queries look back 3 minutes.

A CronJob-only app is judged on its newest finished Job. A version that has not run yet is listed as `skipped` when
the previous run succeeded (a later failure raises `KubeJobFailed`), else `not_measured`. Images are compared, so a
changed script or config with the same image counts as run.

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

History: the revert parts below (requirement 3 and its token, the revert bullet, the revert proof under Widening) are
not built and will not be (Argus, 2026-12-22): a failed check is reported and the day shift reverts by hand.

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
