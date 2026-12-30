# Runbook: self-hosted Renovate cut-over (tsk-2026-11-20-933, plan F1)

**Stand 2026-12-21, variant "PRs only":** `dryRun` is off, nothing automerges (last packageRule in
`.renovaterc.json5`), at most 2 new PRs per hour and 10 open. For this variant Argus dropped the order below: the
hosted app has been silent since 2026-11-25 and there are no `renovate/*` branches. At the time, the exporter
still monitored `renovate[bot]` in case the hosted app resumed activity. After the first run read back: at most 2 PRs, 0 merges.

The rest of this runbook is the full variant (automerge back on). It still needs step 1 and a new Argus read, and the
post-merge guard has to be live. The original start: the CronJob `renovate/renovate` (01:30 and 04:30
Europe/Amsterdam) ran in `dryRun: "full"`, and automerge comes on only in this order (Argus C5). Every step writes its own uniquely named evidence file (UTC stamp in the name, never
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

The `"dryRun": "full"` line in `kubernetes/main/apps/renovate/renovate/app/config/config.json` is gone since
2026-12-21. The hosted app was uninstalled on 2026-12-22. On 2026-12-30 we removed `renovate[bot]` and its
email address from `RENOVATE_BOT_LOGINS` and `RENOVATE_AUTHOR_EMAILS` in `observability/aiops/app/exporter.yaml`.
Both now track only `sheijden-mac-mini-agent[bot]`. After the first live run:
- close the stale hosted dashboard, issue #1 (authored by `renovate[bot]`), with a comment that points to the new one;
- read back the new dashboard issue and the PRs. Automerged PRs must show all pr-checks jobs green before their merge.

Rollback at any point: set `suspend: true` on the CronJob (git), or put `"dryRun": "full"` back in `config.json`.

## family-ai image PRs: test gate and rollback after merge (wq-377)

Renovate never automerges `kubernetes/main/apps/family-ai/**` (label `family-ai/test-gate-required`; open-webui,
chat-retention and kennisdienst move in one PR, label `family-ai/same-image-group`). It posts no commit status
(token has no status write, main has no branch protection), so the gate is the PR-body checklist: T1 toolset green,
same tag@digest everywhere, pr-checks green, fresh VolSync snapshot just before the merge.

Rollback after merge (read back within 15 minutes: pods Ready and one real chat):
1. `git revert <merge sha>`, push to main, `just main sync-ks flux-system <app>`; read back the image on the pod.
2. If the new version migrated the SQLite DB (Open WebUI schema change), the revert alone is not enough: stop the
   app, restore the PVC from the VolSync snapshot taken in step 4 of the checklist, then start it.

## Not in this runbook

Widening automerge to minor and all apps waits for the post-merge guard (Argus C3/C4):
`docs/design/renovate-postmerge-guard.md`.
