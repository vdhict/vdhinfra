# Runbook: self-hosted Renovate cut-over (tsk-2026-11-20-933, plan F1)

The CronJob `renovate/renovate` (01:30 and 04:30 Europe/Amsterdam) starts in `dryRun: "full"`. `dryRun` comes off
only in this order (Argus C5). Every step writes its own uniquely named evidence file (UTC stamp in the name, never
overwritten) under the private evidence folder for tsk-2026-11-20-933. Each step gets one change-log line.

## Preconditions

- Argus C1-C3 are on main: the gate paths are out of automerge, the key is only in the initContainer, and the
  automerge scope is the old one. The C1 test is green: `python3 hack/ops/renovate/tests/test_renovate_policy.py`.
- Flux has applied the namespace, CNPs, ExternalSecret and CronJob from main. Check with
  `flux get ks renovate renovate-network-policies` and `kubectl -n renovate get cronjob,externalsecret`.

## 1. Hosted app off (owner step, one click)

Sander, on github.com as the vdhict account:
Settings → Applications → Installed GitHub Apps → Renovate → Configure → Repository access → remove
`vdhinfra` (or Suspend the installation). This can be reversed. Nothing else needs the owner's login.

## 2. Readback: the hosted app is gone

The team's App cannot list other apps' installations, so the readback has two parts:
- Sander's screenshot or a statement that vdhinfra is no longer in the Renovate app's repository list, AND
- one full night with no `renovate[bot]` activity:
  `gh api "/repos/vdhict/vdhinfra/issues?creator=renovate%5Bbot%5D&state=all&sort=updated&per_page=1" --jq '.[0].updated_at'`
  is unchanged, and `gh api /repos/vdhict/vdhinfra/branches --paginate --jq '.[].name' | grep -c '^renovate/'` shows
  no new branches.

## 3. One in-cluster dry run (vendor image, new schedule strings)

`kubectl -n renovate create job renovate-dryrun-$(date -u +%Y%m%dt%H%M%S) --from=cronjob/renovate`.
Pass criteria, all read back in Loki (`{namespace="renovate"}`) and from the Job:
- the initContainer logs `permissions={"contents":"write","issues":"write","metadata":"read","pull_requests":"write"} repos=["vdhinfra"]`;
- the Job is Complete, with no `Invalid schedule` and no `Failed to look up` lines;
- 0 lines containing `ghs_`, and 0 lines containing `BEGIN` together with `PRIVATE KEY`;
- `kubectl -n renovate get pod -l job-name=<job> -o jsonpath='{.items[0].spec.containers[0].volumeMounts[*].name}'`
  does not list `github-app-key`.
If any criterion fails, stop. `dryRun` stays on, and the cause is fixed first.

## 4. dryRun off

One commit removes the `"dryRun": "full"` line from `kubernetes/main/apps/renovate/renovate/app/config/config.json`.
The same commit drops `renovate[bot]` from `RENOVATE_BOT_LOGINS`/`RENOVATE_AUTHOR_EMAILS` in
`observability/aiops/app/exporter.yaml`. After the first live run:
- close the stale hosted dashboard, issue #1 (authored by `renovate[bot]`), with a comment that points to the new one;
- read back the new dashboard issue and the PRs. Automerged PRs must show all pr-checks jobs green before their merge.

Rollback at any point: set `suspend: true` on the CronJob (git), or put `dryRun` back.

## Not in this runbook

Widening automerge to minor and all apps waits for the post-merge guard (Argus C3/C4):
`docs/design/renovate-postmerge-guard.md`.
