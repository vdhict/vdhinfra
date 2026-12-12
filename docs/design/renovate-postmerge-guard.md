# Design: Renovate post-merge guard (tsk-2026-11-20-933, Argus C3/C4). NOT BUILT

Status: design only. Until this is live, Renovate automerges the **old scope**:
- home-automation images and charts (minor, patch, digest);
- mise tools;
- patch and digest on non-critical paths.

Everything is PR-based and gated by pr-checks. The team decision of 2026-12-11 (patch, minor and digest for all
apps) waits for this guard.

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
