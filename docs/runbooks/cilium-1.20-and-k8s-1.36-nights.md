# Runbook: Cilium 1.20 (night 28 to 29-12) and Kubernetes 1.36 (night 29 to 30-12)

- Card tsk-2026-12-21-135. Owner's yes: 22-12-2026, both nights, 02:00 to 04:00 local. He knows a failure can mean a longer
  outage.
- This page holds only what is specific to these two nights. The Kubernetes wrapper, the etcd snapshot and the etcd restore
  live in `talos-k8s-upgrade-track-f.md` (called "track F" below); they are not repeated here.
- Times are Europe/Amsterdam unless marked UTC. Written 22-12-2026 by Heph from read-only measurements. Nothing was changed on
  the cluster. "Measured" = read live that evening; "derived" = concluded from source or docs.

## 1. Must be done before 28-12 (without these, do not start)

| # | What | Why | Who |
|---|---|---|---|
| B1 | L2 lease alerts must accept the new lease name (§3, C1) | Cilium 1.20.6 renames every L2 lease. Our alert looks for the old name, so about 3 minutes after the old leases are cleaned up the **critical** gateway alert fires for all four gateways, in the night, while everything works. It would also hide a real loss of announcement | Heph, PR plus promtool test. One form for both names: wrap the `kube_lease_renew_time` side (lines 60 and 89) in `label_replace(..., "lease", "$1-$2", "lease", "([^.]+)[.](.+)")`. Merge it before the night; it also works on 1.19 |
| B2 | A script for the Cilium night | `track-f-step.sh` knows F2, F3 and F4, not Cilium. `hack/ops/pqc-roll-cilium.sh` is the nearest, but it pushes one commit, undoes it to the version before, and waits on one hop only | Heph builds, Argus reviews once |
| B3 | A real pod-to-pod check | `pqc-cilium-check.sh sweep` reports success with **zero** pairs, and the `pqc-test` namespace holds no pods now (measured). The network check of the night would be green without testing anything. Put the probe DaemonSet back for the nights and make "pairs = 0" a failure (6 nodes = 30 pairs) | Heph |
| B4 | `track-f-step.sh --dry-run F4 --from v1.35.12 --to v1.36.8` on today's cluster | The last F4 dry run was on Talos 1.12 and was red by design. Expected now: green, one WARN on talenv | Heph, on the Mini |
| B5 | Argus verdict per night (plan §9) | Rule of track F. One verdict on B2 and both step commits | Argus |
| B6 | The two step PRs ready and green, not merged (§4.1, §5.1) | At night only merge, never write | Heph |
| B7 | Named starter for the nights (§6) | The unattended team session may not write to the cluster; a job on the Mini has to do it | Larry decides, Heph installs |

Not needed first (the order in the plan is corrected): **Flux 2.10** and **F6**. Flux 2.9 lists Kubernetes 1.36 (>= 1.36.0) in its
own release notes, so 2.9.6 can stay. 2.10 is needed before 1.37. F6 has no technical link with either night.

Keep still from 27-12 until both nights are green: the postgres16 move to the backup plugin (PR 377: restarts the primary, and
the F4 pre-check wants a completed backup younger than 24 h), Envoy Gateway, CoreDNS, Rook, CNPG operator, Flux itself.

## 2. State on 22-12 (measured)

Six nodes Ready on Kubernetes v1.35.12, Talos v1.14.8, kernel 6.18.67, containerd 2.3.8. Cilium agents 6 of 6 on 1.19.8, operator 1.
HelmReleases all Ready; Kustomizations all Ready, or without status, outside a reconcile wave. etcd database about 165 MB. Three
PodDisruptionBudgets allow 0 disruptions (postgres16, forge-pg, immich-pg); they matter only for a drain, and neither night drains.

Deprecated APIs still requested (`apiserver_requested_deprecated_apis`): core `v1` Endpoints (deprecated, not removed in 1.36),
`cilium.io/v2alpha1` CiliumLoadBalancerIPPool and `v2alpha1` CiliumNodeConfig. None carries a `removed_release`.

Targets: Cilium 1.19.12, then 1.20.6 (both released 17-12). Kubernetes 1.36.8 (8-12). Newer patch out before the night: do not
take it, the trial was done with these.

Last production agent roll (20-12, 12:32, same chart settings, 1.19.8): all six agents done in about 2 minutes; 0 failed probes in the
minutes around it, at 1 minute resolution. The test cluster did 1.19.8, 1.19.12, 1.20.6, restart and back to 1.19.12 on 22-12: 5 of 379
probes failed, all before the first upgrade.

## 3. What breaks, held against our files

Support: Cilium 1.20 is tested with Kubernetes 1.33 to 1.36 [S2]. Talos 1.14 supports 1.33 to 1.37 [S5].

### Cilium 1.19 to 1.20 [S1]

| # | Change | Us? | Where |
|---|---|---|---|
| C1 | L2 lease name goes from `cilium-l2announce-<ns>-<svc>` to `cilium-l2announce-<ns>.<svc>` (1.20.5, not in the upgrade notes; read in the source of 1.19.12 and 1.20.6 [S3]) | **YES** | `kubernetes/main/apps/observability/cilium-l2-rules/app/prometheusrule.yaml`, alerts at lines 48 and 77. Also two old one-off scripts: `hack/ops/chg-2026-10-05-031-envoy-forge-window.sh:80`, `hack/ops/chg-2026-11-02-012-stage2-verify.sh:159` |
| C2 | Latest patch of the present minor first | **YES** | `kubernetes/main/apps/kube-system/cilium/app/ocirepository.yaml:12` is 1.19.8, so 1.19.12 goes first |
| C3 | L7 and DNS proxy runs in the agent and restarts: connections through it break and reconnect | **YES, seconds per node** | `helmrelease.yaml:62-63` (Envoy inside the agent). Of 121 network policies some have DNS or HTTP rules; pods with `toFQDNs` lose name lookups while their agent restarts |
| C4 | `CiliumLoadBalancerIPPool` v2alpha1 deprecated | Warning only | `networks.yaml:2`. `v2` is already the stored version in 1.19.8 and v2alpha1 is still served in 1.20.6. Change it in daytime after both nights, not in the night. Lines 11 and headscale `l2-policy.yaml:6` stay: `CiliumL2AnnouncementPolicy` has only v2alpha1 |
| C5 | `CiliumNodeConfig` v2alpha1 "removed" | No | None in git. The CRD of 1.20.6 still serves it. No CRD version that 1.19.8 stores is dropped in 1.20.6 (all CRDs compared), so no stored-version trap |
| C6 | `kafka`, `l7`, `l7proto` rules removed | No | 0 in 121 live policies and in git |
| C7 | `toServices` with `toPorts` now denies when the service is missing | No | 0 uses |
| C8 | Policy without `spec` refused | No | 0; all 121 policies Valid |
| C9 | With `socketLB.hostNamespaceOnly: true`, pod traffic to a NodePort is balanced at the pod, so policies must allow the backend | Setting yes, use no | `helmrelease.yaml:152-154`. No manifest points a pod at one of our NodePorts; spegel's 30021 is used by containerd on the host |
| C10 | Gateway API 1.6.1 minimum, TLSRoute | No | We use Envoy Gateway; Cilium's gateway is off, no TLSRoute |
| C11 | `encryption.ipsec.interface`, `encryptedOverlay`, old strict mode removed | No | `helmrelease.yaml:55-59` sets only `secretName` |
| C12 | CNI config version 1.0.0 | No | No custom CNI config; `cni.exclusive: false` stays |
| C13 | `upgradeCompatibility` | No | Not set; the 1.20.6 chart has no switch above 1.18, so setting it changes nothing |
| C14 | Mutual auth, Cluster Mesh, BGP, Azure, ENI, certgen in cronJob mode | No | Not used |
| C15 | Metrics removed or with new labels | No | No rule or dashboard of ours uses them |

Our own setting, not a Cilium change: `helmrelease.yaml:18-21` has `retries: 3`. A failed upgrade would be rolled back and tried again up to
three times, each up to 15 minutes. That is not wanted at night. The step commits set `retries: 0` and `remediateLastFailure: true` (one
try, then one automatic rollback [S7]); restore `retries: 3` afterwards.

### Kubernetes 1.35 to 1.36 [S4]

| # | Change | Us? | Where |
|---|---|---|---|
| K1 | Leading zeros and ambiguous CIDRs refused in built-in APIs | No | All YAML under `kubernetes/` scanned. The `172.16.2.8x/23` lines in `talconfig.yaml` are Talos machine addresses, not Kubernetes API fields |
| K2 | `gitRepo` volumes off for good | No | 0 uses in our manifests |
| K3 | Service `externalIPs` deprecated, warning | No | 0 live. `envoy-gateway/gateway/status-keeper.yaml:107-111` only strips them |
| K4 | `volume_operation_total_errors` renamed; three cAdvisor metrics gone | No | 0 uses in rules |
| K5 | Flex volumes, in-tree Portworx, `scheduling.k8s.io/v1alpha1`, webhook config v1alpha1 removed | No | 0 uses |
| K6 | DRA status needs finer RBAC | No | No ResourceClaim or DRA driver in git |
| K7 | SELinux mount options unconditional | Derived: no | 0 `seLinuxOptions` in git; the Ceph volume mount in the post-check would show it |
| K8 | API server defaults, new controllers | No flags of ours clash | `talos/patches/controller/cluster.yaml:17-29` sets only `enable-aggregator-routing` and two bind addresses |
| K9 | kubectl skew | Fine for 4 jobs, low for 1 | `alpine/k8s:1.35.12` is one minor behind, allowed. `devtenant/e2e-dotnet/app/cronjob.yaml:101` uses kubectl 1.33.4: three behind, a test job, fix in daytime |

Rest of the platform against 1.36: cert-manager 1.21 (1.33 to 1.36), Envoy Gateway 1.10 (1.34 to 1.37), External Secrets 2.15 (tested 1.37), Rook
1.21 (1.32 to 1.37), CNPG 1.30 (1.34 to 1.36), Flux 2.9 (1.34 to 1.36), metrics-server 0.8 (1.31 and up): all fine by their own pages [S6].
Not read: VolSync 0.13, OpenEBS 4.4, spegel 0.6, Intel device plugins 0.35, node-feature-discovery 0.18, kube-prometheus-stack 78.5. No removed
API is used by any client (measured), so the risk is low; Heph reads them before 28-12.

## 4. Night 1: Cilium, Tuesday 29-12, 02:00 to 04:00

### 4.1 Step commits (two PRs, prepared and green before 28-12)

- P1: `ocirepository.yaml` tag `1.19.12`, and `helmrelease.yaml` `upgrade.remediation: {retries: 0, remediateLastFailure: true}`.
- P2: tag `1.20.6`. Values stay as they are.

A merge to main is not yet a roll: `flux-deploy-promote` moves the `deploy` branch, then Flux picks it up. The script waits for `deploy` to
carry the commit, asks Flux to reconcile, and only then starts its clock.

### 4.2 Timeline

| Time | Step | Measure (all must hold) | Stop when |
|---|---|---|---|
| 01:30 | No more merges to main by the team; night lock on (brew upkeep skips) | lock file present | |
| 02:00 | Pre-check | 6 nodes Ready; agents 6 of 6; loopback rule `127.0.0.0/8` on all six (tsk-2026-12-21-505); Ceph clean; Flux all Ready within 10 min; home canary green; sweep 30 of 30; IPsec errors noted per node; no critical alert; B1 live | Any red: do not start, try the next night. Not green by 02:20: do not start |
| 02:05 | etcd snapshot: `track-f-step.sh snapshot pre-cilium` | readback ok, `.age` written | Red: do not start |
| 02:10 | Merge P1 (1.19.12) | HelmRelease UpgradeSucceeded; agents 6 of 6 on 1.19.12 and Ready | Not done 15 min after Flux starts, or any agent in CrashLoop, or 2 agents not Ready at once |
| 02:20 | Check A (§4.3), then 5 min quiet | all green | Red: back to 1.19.8. End of the night |
| 02:30 | Merge P2 (1.20.6). **Not later than 02:50** | as above, on 1.20.6 | as above. After 02:50: stay on 1.19.12, which is a good end state |
| 02:40 | Check A, then 10 min quiet | all green | Red: §4.4 |
| 02:55 | The script restarts one agent (node02) and checks it returns | new pod Ready within 3 min, loopback rule still there | Red: §4.4 |
| 03:00 | Check A once more; record; lock off | | Last moment to decide on going back: **03:15**. The rollback then ends before the postgres16 backup at 03:30 (02:30 UTC) |

Expected effect: a few seconds per node for traffic that starts then, open connections through the L7 proxy break once, LAN addresses may move to
another node. During the roll an old and a new agent use different lease names, so two nodes can answer for one address for a short time (derived);
the trial did not show loss.

### 4.3 Check A

1. DaemonSet cilium 6 updated and 6 Ready, 0 restarts; operator, Hubble relay and UI Ready.
2. `cilium-dbg status` OK and encryption `IPsec` on all six; IPsec error counters not rising over 2 minutes.
3. Sweep 30 of 30 pairs. A **new** pod with a Service on every worker starts within 60 s and answers.
4. DNS from a pod with a `toFQDNs` policy; HTTP through the internal, external, forge and family gateway: no 000 and no 5xx.
5. Every LoadBalancer address answers ARP from the LAN, Home Assistant (.237) and MQTT (.244) first. Exactly one held lease per service.
6. Home canary (track F §5.1). `probe_success`: no target down longer than 2 minutes that was up before.
7. All 124 Cilium policies Valid. Drops with reason "Policy denied" not above twice the hour before.

### 4.4 Way back

| Failed at | Way back | Time | Note |
|---|---|---|---|
| Pre-check, snapshot | Nothing to undo | 0 | |
| 1.19.12 | Helm rolls back by itself once; the script reverts P1 in git | about 5 min | Patch inside one minor |
| 1.20.6 | Helm rolls back by itself to 1.19.12; the script reverts P2 in git (never to 1.19.8 in one go) | about 5 min | Practised on the test cluster 22-12. Do not use new 1.20 features that night |
| One agent stays down | Delete that pod once; then reboot that node only (`talosctl reboot`; node03 carries Home Assistant, node01 the postgres16 primary, whose disruption budget blocks a drain) | 5 to 10 min | A person decides; the script does not reboot |
| Git or Flux not reachable because the network is down | On the Mini: `kubectl -n kube-system rollout undo ds/cilium` and the same for the operator; revert git afterwards, or Flux puts 1.20.6 back | 5 min | The API address (`127.0.0.1:7445`, KubePrism) does not depend on Cilium |

No step of this night is without a way back. The etcd snapshot is there for tomorrow's comparison, not for undoing Cilium.

## 5. Night 2: Kubernetes 1.36.8, Wednesday 30-12, 02:00 to 04:00

Start only if night 1 ended on 1.20.6 and stayed green all day (no new critical alert, no rising IPsec errors, no agent restarts). On
Cilium 1.19 the Kubernetes night does **not** happen: 1.19 is tested to 1.35 only. The wrapper does not check this; the starter must.

### 5.1 Step commit

`kubernetes/main/talos/talenv.yaml`: `kubernetesVersion: v1.36.8`. This commit is the step (track F §2). It lies under `kubernetes/`, so merging it starts a
Flux wave of a few minutes; the wrapper waits up to 10 minutes for it.

### 5.2 Timeline

| Time | Step | Measure | Stop when |
|---|---|---|---|
| 01:30 | No more merges; agents 6 of 6 on 1.20.6; loopback rule on six nodes | | Not so: do not start |
| 01:45 | Merge the talenv commit | on origin/main | |
| 02:00 | `track-f-step.sh F4 --from v1.35.12 --to v1.36.8` from a fresh checkout of main: pre-check, lock, snapshot | exit code; snapshot readback and `.age` ok | Exit 3 or 6: nothing changed. Revert the talenv commit **the same night**, else the next `apply-config` upgrades by accident |
| about 02:10 | `upgrade-k8s`: control plane node by node, then the kubelets | log | **Point of no return: the first kube-apiserver on 1.36** |
| about 02:20 | Post-check by the wrapper (track F §5.2) | six kubelets and all control-plane pods on 1.36.8, `/readyz`, etcd 3 of 3, canary, Flux | Red: the wrapper restarts `upgrade-k8s` once, then halts (exit 5) and keeps the lock |
| about 02:35 | Extra: new pod with a Ceph volume on every worker; Check A 3, 4, 5; External Secrets Ready count as before; one CNPG backup asked for and completed | all green | Red: no undo; §5.3 |
| 03:00 | Record. If exit 0: lock is off | | |
| Morning | Then, and not earlier, the snapshot retention script (track F §9) | | |

The patch run of 20-12 took 7 minutes for the same path. The minor took place only on the test cluster (2 of 2013 probes failed).

### 5.3 Way back, said plainly

| Until | Way back |
|---|---|
| Before the first 1.36 API server | Revert the talenv commit. Nothing else changed |
| **From the first 1.36 API server on** | **None that is automatic or gentle.** `upgrade-k8s` refuses 1.36 to 1.35. Only the etcd restore of track F §6.1: by hand, all cluster changes since the snapshot are lost, the API is away for minutes, and it was practised only on a test cluster without Flux, Ceph, CNPG or Home Assistant |
| After the reset in the etcd restore | None. The only copy of the present state is the one from step 4 there |

So the first answer to trouble is **forward**: run `upgrade-k8s` again (Sidero: safe to restart). A half-way cluster (control plane 1.36, kubelets 1.35) is a
supported mix and the pods keep running, so a halt can wait until morning. Restore only when the API stays down or the canary is red and forward
does not help, with the owner told first. No script ever starts the restore.

The restore that night does not need the owner's key: the wrapper leaves the readable `.db` of the snapshot next to the `.age` until the retention script
runs. That is why retention waits until morning.

## 6. Who runs it

1. A one-shot job on the Mini at the slot time, started by launchd or a detached tmux with `caffeinate`, as in the nights of 19 and 20-12: plain scripts, no
   AI session in the loop. Night 1 runs the script of B2, night 2 a small starter that checks "Cilium 1.20.6, night 1 green, today is 30-12" and
   then calls the wrapper. Both refuse outside their own date and 02:00 to 04:00.
2. The unattended team session only reads: the cluster is closed to its writes, and that stays so.
3. Automatic undo exists in night 1 only. In night 2 the script stops and reports.
4. Messages: ntfy without sound at night (AGR-074). A halt with the canary **green** waits for the morning. Canary red for 20 minutes: the owner sleeps
   in the house and has accepted the risk; the message is still silent, so a person of the team (Larry's session) reads it at the first run after.
5. The day after each night: Heph reads evidence, alerts and `probe_success`, and puts one line on the card.

## 7. After both nights (daytime)

`networks.yaml:2` to `cilium.io/v2`; `retries: 3` back; probe DaemonSet of B3 away; the kubectl 1.33.4 image; comments that name "Cilium v1.19";
Renovate lanes for Kubernetes and Cilium. Kubernetes 1.37 waits for Cilium 1.21, CNPG 1.31 and Flux 2.10.

## Sources (read 22-12-2026)

- [S1] Cilium 1.20 upgrade guide and notes: <https://docs.cilium.io/en/v1.20/operations/upgrade/>
- [S2] Cilium 1.20 with Kubernetes: <https://docs.cilium.io/en/v1.20/network/kubernetes/compatibility/>
- [S3] Lease name: `pkg/l2announcer/l2announcer.go`, line 826 in <https://github.com/cilium/cilium/blob/v1.19.12/pkg/l2announcer/l2announcer.go>, line 914 in
  <https://github.com/cilium/cilium/blob/v1.20.6/pkg/l2announcer/l2announcer.go>; changelog <https://github.com/cilium/cilium/blob/v1.20/CHANGELOG.md>
- [S4] Kubernetes 1.36: <https://github.com/kubernetes/kubernetes/blob/master/CHANGELOG/CHANGELOG-1.36.md>
- [S5] Talos 1.14: <https://docs.siderolabs.com/talos/v1.14/getting-started/support-matrix>
- [S6] <https://cert-manager.io/docs/releases/>, <https://gateway.envoyproxy.io/news/releases/matrix/>,
  <https://external-secrets.io/latest/introduction/stability-support/>, <https://cloudnative-pg.io/docs/1.30/supported_releases/>,
  <https://github.com/rook/rook/blob/release-1.21/Documentation/Getting-Started/Prerequisites/prerequisites.md>,
  <https://github.com/fluxcd/flux2/releases/tag/v2.9.0>, <https://github.com/kubernetes-sigs/metrics-server>
- [S7] Flux HelmRelease remediation: <https://fluxcd.io/flux/components/helm/helmreleases/>
