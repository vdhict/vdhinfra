# Teamregie "stalled flows": metrics without a Prometheus path

Card tsk-2026-10-30-122, change chg-2026-10-30-003. Author: Daedalus, 2026-11-26. Status: accepted (Argus GO WITH CONDITIONS C1-C9, 2026-11-26T06:28:27Z,
`ops/evidence/chg-2026-10-30-003/argus-teamregie-metrics-20261126T062827Z.txt`); platform part built under wq-145
(2026-11-30). Sections marked "as built" record where the build follows the conditions.

## Context

Teamregie (ns `mypka`, Deployment `teamregie`, source `cluster-wires/teamregie/`, `deploy/teamregie/`) wants to show
stalled flows: heartbeat freshness of the family wires and the last success of the mypka CronJobs. The data is in
Prometheus (`observability/prometheus-operated:9090`). Atlas proposed on 30-10 (changes.jsonl, chg-2026-10-30-003):
recording rules, then prom-label-proxy that lets through only those names, then one CNP from the teamregie sync
container to the proxy.

What exists today (measured 2026-11-26):

- Prometheus has no per-metric read authorization. `enableAdminAPI: true` was set at review time (since switched
  off, chg-2026-11-26-001, Argus SF1)
  (`kube-prometheus-stack/app/helmrelease.yaml:124`). Any pod that reaches :9090 can read every series and can call
  `/api/v1/admin/tsdb/delete_series` and `/snapshot`.
- The platform CCNP `mypka-tenant-egress-boundary` (`apps/mypka/boundary/app/clusterwide-networkpolicy.yaml`)
  egress-denies every namespace except kube-system, devtools, network and mypka. Deny wins over any tenant CNP. So
  mypka cannot reach `observability` today, and a proxy there is unreachable without a platform carve-out.
- The teamregie CNP (`deploy/teamregie/networkpolicy.yaml`) allows egress only to DNS and forgejo :2222. The pod
  has `automountServiceAccountToken: false`. The CCNP also denies the kube-apiserver.
- The source series:
  - `kube_cronjob_status_last_successful_time`, `kube_cronjob_spec_suspend` and `kube_cronjob_status_last_schedule_time`
    from kube-state-metrics.
  - `namespace_cronjob:kube_job_failed_created_timestamp:max`, already recorded by `mypka-wires-alerts`.
  - The Mac textfile metrics `pka_heartbeat_check_{last_run_timestamp_seconds,wires_checked,wires_stale}`
    (`job="mac-node"`, labels `host`, `role`, `instance`). The textfile set also has `node_textfile_mtime_seconds`,
    whose `file` label holds a home-directory path. That must never cross.

**prom-label-proxy checked against upstream** (README and `injectproxy/routes.go`, v0.16.2 of 2026-11-04). It injects
one *label* matcher (`-label` with one or more `-label-value`, which become a regex) into every request. It has no
metric-name allow-list. Using `__name__` as the enforced label is undocumented and unvalidated. It also keeps
`/federate`, `/api/v1/query_range`, `/series`, `/rules`, `/alerts` and `query_exemplars` routed. Unregistered paths
get a 404, so the admin API stays closed. It is the wrong tool for "only these N names".

## Options

| | Option | Isolation | Cost |
|---|---|---|---|
| A | prom-label-proxy with `-label=__name__` | Relies on undocumented behaviour; extra routes stay open; needs a CCNP carve-out into observability | ~4 h + CCNP change |
| B | A small fixed-query proxy that serves N named queries over HTTP | Good, but it is our own network-facing code (a derived image, or a script image), plus a CCNP carve-out | ~6 h + CCNP change + code review |
| C | **Push.** A platform CronJob in observability runs one fixed query and writes a ConfigMap in mypka. Teamregie mounts it read-only. | **No network path from mypka to observability at all**; CCNP and teamregie CNP unchanged | ~4 h platform + ~2 h teamregie |
| D | Remote-write the recording rules to a second TSDB inside mypka | Clean, but a second Prometheus to run for 8 series | ~8 h + ongoing |

## Decision

**Option C.** The tenant pulls nothing. Platform code with normal Prometheus access pushes a small, validated JSON
document across the boundary. The kubelet delivers it as a volume, so teamregie needs neither the API server nor
Prometheus. Atlas's step 1 stays: the recording rules are the contract, and the writer only ever asks
`{__name__=~"teamregie:.+"}`. Atlas's steps 2 and 3 (proxy plus tenant CNP) are dropped, because the CCNP already
gives the isolation they were meant to buy.

```
kube-state-metrics ─┐                    PrometheusRule teamregie-flows (observability)
mac-node textfile ──┴─> Prometheus ──────> teamregie:* recording series (labels: cronjob | host only)
                            ^ GET /api/v1/query  (single fixed query, writer pod only, CNP-scoped)
                            |
              CronJob teamregie-flows-writer (observability, */5, python stdlib)
                            | validate names/labels/size -> PATCH configmaps/teamregie-flows (ns mypka, one resourceName)
                            v
              ConfigMap mypka/teamregie-flows  (label vdhinfra.io/boundary=platform; tenant UPDATE/DELETE denied by VAP)
                            | kubelet volume, optional: true, read-only
                            v
              teamregie pod, container "sync" only -> /run/teamregie/data/flows.json -> web renders
   mypka ──X──> observability   (CCNP egressDeny, unchanged)
```

### Exact series (PrometheusRule `teamregie-flows`, group interval 1m)

| Record | Expression (shape) | Labels kept |
|---|---|---|
| `teamregie:cronjob_last_success_timestamp_seconds` | `max by (cronjob) (kube_cronjob_status_last_successful_time{namespace="mypka"})` | cronjob |
| `teamregie:cronjob_last_schedule_timestamp_seconds` | `max by (cronjob) (kube_cronjob_status_last_schedule_time{namespace="mypka"})` | cronjob |
| `teamregie:cronjob_suspended` | `max by (cronjob) (kube_cronjob_spec_suspend{namespace="mypka"})` | cronjob |
| `teamregie:cronjob_last_failed_job_timestamp_seconds` | `max by (cronjob) (namespace_cronjob:kube_job_failed_created_timestamp:max{namespace="mypka"})` | cronjob |
| `teamregie:wires_heartbeat_last_run_timestamp_seconds` | `max by (host) (pka_heartbeat_check_last_run_timestamp_seconds{job="mac-node"})` | host |
| `teamregie:wires_heartbeat_checked` | `max by (host) (pka_heartbeat_check_wires_checked{job="mac-node"})` | host |
| `teamregie:wires_heartbeat_stale` | `max by (host) (pka_heartbeat_check_wires_stale{job="mac-node"})` | host |

`max by` drops `instance`, `role`, `job` and `file` by construction. Roughly 30 series at today's 9 CronJobs and 2 hosts.

### Writer contract (enforced in code; it refuses to write on any violation)

- Exactly one request: `GET /api/v1/query?query={__name__=~"teamregie:.+",job="",instance=""}`. The `job=""` and
  `instance=""` matchers exclude a scraped look-alike (a Mac textfile metric named `teamregie:*` always carries both);
  the mac-node ScrapeConfig also drops `teamregie:*` at scrape time (Argus C5).
- `host` must be in an explicit allowlist (`ALLOWED_HOSTS=vdhmini01,vdhllmsrv01`), not the regex alone (Argus C6).
- The target ConfigMap must carry `vdhinfra.io/boundary=platform` and no `ownerReferences`, or the writer exits 1
  and writes nothing. It writes with PUT carrying the resourceVersion it read, `data.flows.json` only; never create,
  never server-side apply (Argus C3).
- Every result must have a name from the 7 above. Label keys must be a subset of `{__name__, cronjob, host}`. A label
  value must match `^[a-z0-9-]{1,63}$`. At most 64 series, and at most 16 KiB of JSON.
- Output key `flows.json`: `{"generated_at": <unix>, "series": [{"name", "labels", "value"}]}`.
- If Prometheus is unreachable or returns an error, the writer logs one line, writes nothing and exits 0, so there is
  no failed Job and no KubeJobFailed. On a contract violation it exits 1: that is a real defect, and one warning to
  ntfy (day route) is wanted.

### Objects (all platform-owned in vdhinfra; teamregie gets a small change in cluster-wires)

- `apps/observability/teamregie-flows/`: the PrometheusRule (plus promtool tests in `hack/promtool-tests/`), the script
  ConfigMap, the CronJob, the ServiceAccount, and **one CNP** for the writer pod: egress to the Prometheus pods :9090,
  kube-apiserver :6443 and kube-dns :53; ingress none.
- `apps/mypka/boundary/app/`:
  - ConfigMap `teamregie-flows`, labelled `vdhinfra.io/boundary=platform`, with Flux annotation
    `kustomize.toolkit.fluxcd.io/ssa: IfNotPresent` so that Flux does not fight the writer.
  - Role `teamregie-flows-writer`: `get`, `patch`, `update` on `configmaps` with `resourceNames: [teamregie-flows]`
    only.
  - A RoleBinding to `observability/teamregie-flows-writer`.
  - `configmaps` added to the `resourceRules` of the VAP `mypka-platform-objects` for UPDATE and DELETE, plus
    CREATE: the tenant may not create `teamregie-flows` or any ConfigMap labelled `vdhinfra.io/boundary=platform`
    (Argus C1, C2).
  - As built: the ConfigMap, Role and RoleBinding live in their own Flux Kustomization `mypka-teamregie-flows`
    (`apps/mypka/boundary/teamregie-flows/`), which `dependsOn` `mypka-boundary`; the writer Kustomization
    `teamregie-flows` `dependsOn` that one. So the VAP rule applies first, and a revert of the writer prunes CM, Role
    and RoleBinding together while the VAP rule (its own commit) stays (Argus C9).
- Image: `docker.io/library/python:3.13.15-bookworm@sha256:227b6570d6ee07061ae6ca2eb04dedfb6d2b34045835f343065b9869e4d427ea`.
  This vendor image is already pinned on main and tracked by Renovate in `family-ai` (cloud-cutover, cloud-digest)
  and in vikunja-sync. No derived image. The
  script uses the stdlib only: urllib, plus the SA token for the API server.
- Securitycontext: non-root, read-only root filesystem, all capabilities dropped, `seccompProfile: RuntimeDefault`.
  Settings `concurrencyPolicy: Forbid`, `backoffLimit: 0` and `activeDeadlineSeconds: 60`.
- cluster-wires (Mack's team):
  - Add a `configMap` volume `teamregie-flows` (`optional: true`, read-only) to the **sync** container only.
  - sync copies it to `$TEAMREGIE_DATA/flows.json`.
  - web shows a row as "onbekend" when the file is missing, or when `generated_at` is older than 15 min.
  - The teamregie CNP is unchanged.

### Threat model

| A compromised teamregie pod (or any mypka pod) | Atlas's proposal, direct :9090 | Recommended (C) |
|---|---|---|
| Reads | Every cluster series and label value: LAN IPs, host paths, HA entities, the client test tenant's metrics, alert annotations | ~30 numbers about its own CronJobs and 2 Mac heartbeat aggregates, already visible to it |
| Writes | Admin API: delete series, snapshot the TSDB | Nothing outside its own pod |
| Network | A carve-out into observability | No change: the CCNP still denies all of observability |
| Forging the status | n/a | The tenant SA cannot UPDATE, DELETE or CREATE the ConfigMap (VAP). It can only lie to its own page through its own sync code. |

**Scope of this boundary (Argus C8).** The VAP, the Role and the CCNP bind in-cluster tenant code (any mypka pod) and
the `mypka-tenant` GitOps identity (the `mypka-wires` Kustomization, i.e. the cluster-wires repo). They do **not**
bind myPKA as an agent on the Mini: that host already holds a cluster-admin kubeconfig, and the myPKA 1Password
service account can read the item that holds it (inc-2026-10-25-002, still open). myPKA could rewrite the
ConfigMap, the Role, the VAP or the writer, or query Prometheus directly. Option C adds no credential myPKA lacks.

**flows.json is display-only.** Nothing may treat it as trusted input: it must never drive alerts, silences,
automation or any decision outside the teamregie page.

The residual risk moves to the writer. It has full Prometheus read and one named ConfigMap write in mypka, which is
the same trust level as `cluster-health`. If the writer were compromised, it could only push at most 16 KiB into
that one ConfigMap.

### Failure behaviour

| Failure | Effect |
|---|---|
| Prometheus or kube-state-metrics down | `generated_at` ages, or rows are missing. After 15 min the rows show "onbekend". No new alert: the existing Prometheus and kube-state-metrics alerts already cover those outages. |
| Writer CronJob suspended or broken | The page goes "onbekend" in the same way. A contract violation gives one KubeJobFailed warning per 5-min run until fixed. That is accepted and goes to ntfy in the daytime only (AGR-074). |
| ConfigMap absent | `optional: true` keeps the pod starting, and the page shows "onbekend". |
| Volume propagation | The kubelet refreshes ConfigMap volumes in about 60–90 s, which is negligible next to a 15-min staleness threshold. |

## Plan

1. **platform (Heph)**:
   - Add the PrometheusRule and promtool tests, then the writer, RBAC, CNP and VAP change.
   - Canary: `kubectl create job --from=cronjob/teamregie-flows-writer` once, then read the ConfigMap back before
     teamregie consumes it.
   - Verify from `main` after the Flux reconcile.
2. **Mack's team**: the sync volume, `flows.json` and the "onbekend" rendering. Atlas bumps the GitRepository pin.
3. **Atlas**: runs the validation plan and writes one changes.jsonl line per step.

## Validation plan (evidence in `ops/evidence/chg-2026-10-30-003/`, uniquely named files)

Positive:

- **P1.** `promtool test rules` with fixtures that carry `file`, `instance` and `role`. The outputs keep only
  `cronjob` or `host`.
- **P2.** After the canary Job, the ConfigMap has `generated_at` within 5 min. Its `teamregie:cronjob_last_success_*`
  values equal `kubectl -n mypka get cronjobs -o jsonpath='{..lastSuccessfulTime}'` for every CronJob.
- **P3.** The page, viewed through envoy-internal as a logged-in user (kiosk-verify), shows the same last-success
  times, and the suspended CronJobs show as paused.

Negative:

- **N1.** From the teamregie `sync` container, a python socket connect to `prometheus-operated.observability:9090`
  times out. The control connect to forgejo :2222 succeeds.
- **N2.** The same test from a throwaway pod in mypka (tenant labels, no CNP) is blocked. That proves the CCNP and
  not just the teamregie CNP.
- **N3.** `flows.json` has no names outside the 7. A grep for `/Users`, `instance`, `file`, `role` and
  IPv4 patterns finds nothing.
- **N4.** Writer contract, as a unit test with a fixture Prometheus response:
  - an extra name, such as `teamregie:bad`, gives exit 1 and nothing written;
  - an extra label, such as `instance`, gives exit 1 and nothing written;
  - more than 64 series gives exit 1 and nothing written;
  - Prometheus unreachable gives exit 0 and nothing written.
- **N5.** `kubectl --as=system:serviceaccount:mypka:mypka-tenant -n mypka patch cm teamregie-flows --dry-run=server`
  is Forbidden by the VAP. The same command with `delete` is also Forbidden. Before the VAP change,
  `kubectl -n mypka get cm -l vdhinfra.io/boundary=platform` returns 0 objects (measured 2026-11-26: 0).
- **N6.** For the writer SA, `kubectl auth can-i` gives `no` on these:
  - `update configmaps/other` in mypka;
  - `get secrets` in mypka;
  - `create configmaps` in mypka;
  - `list pods` anywhere.
- **N7.** Failure: suspend the writer CronJob for 20 min. The page shows "onbekend", and Alertmanager shows no new
  alert in the window. Resume it, and the rows are back within 5 min.

## Rollback

There is no state, so no snapshot is needed. Revert the vdhinfra commit: Flux prunes the writer, the rule, the RBAC,
the ConfigMap and the VAP line. The `optional` volume keeps teamregie Ready, and the page shows "onbekend". Teamregie
side: move the GitRepository pin back. Automatic rollback is the Flux health check on the CronJob Kustomization; the
teamregie Deployment canary is unchanged.

## Open questions for Argus

1. Is it acceptable for a platform writer to push into a tenant namespace (a Role with one `resourceName`)? A pod
   cannot mount a ConfigMap from another namespace, so if the answer is no, the fallback is option B with a CCNP
   carve-out.
2. Should `configmaps` be added to the VAP `mypka-platform-objects` (UPDATE and DELETE by the tenant identity), as
   proposed? Should CREATE of that name also be blocked, in case the platform object is ever deleted?
3. Is it acceptable that wire CronJob names and their suspend state appear on the page? The tenant already owns them.
4. The writer's 5-min run and a 15-min "onbekend" threshold: are these right for the daily wires? Or should teamregie
   use per-wire grace taken from CronJob annotations, the generic rule planned on 30-10?
5. Side finding, out of scope: `enableAdminAPI: true` on Prometheus, and an Ingress `kube-prometheus-stack-prometheus`
   (class `internal`, port 80) still exists. Confirm that no controller serves it, or remove it. Should the admin API
   be switched off in its own change?
