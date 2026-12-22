# Runbook: Cilium 1.20 (night 28 to 29-12) and Kubernetes 1.36 (night 29 to 30-12)

- Card tsk-2026-12-21-135. Owner's yes: 22-12-2026, both nights, 02:00 to 04:00 local, knowing a failure can mean a longer outage.
- **Both nights run in an attended laptop session (Heph).** The unattended team run does none of it: it may not take the snapshot,
  restart an agent or roll back. No attended session from start to end: no night.
- A GO on this page is not a GO on a night. Each night needs its own Argus verdict on the final head of its step PRs.
- Only what is specific to these nights is here. Kubernetes wrapper, etcd snapshot and restore: `talos-k8s-upgrade-track-f.md` ("track F").
- Times are Europe/Amsterdam unless marked UTC. "Measured" = read live on 22-12; "derived" = concluded from source or docs, not seen.
  Revised 22-12 after Argus NO-GO on f00aaaad.

## 1. Must be done before 28-12, 23:00 (one missing: do not start)

| # | What | Done when | Who |
|---|---|---|---|
| B1 | L2 lease alerts accept the old and the new lease name (§3, C1). Built separately, branch `heph/135-l2-lease-names`; the PR is the source for the form | Promtool tests green for old, new and **both at once**; merged; live on 1.19 without a false alert | Heph |
| B2 | Read-only verdict script for the Cilium night: `hack/ops/cilium-night-verdict.py`. It measures and says GO, STOP or TERUG (go back); it changes nothing. The writes below are typed by the session | `vooraf --proef` and `terug --proef` green on today's cluster, with the version of the script that is used in the night. What it covers and what stays hand work: §4.3.1 | Heph |
| B10 | The one-try entry for Cilium in `cluster-apps.yaml` (§3) is on main, with an Argus verdict | `kubectl -n kube-system get hr cilium -o jsonpath='{.spec.upgrade.remediation.retries}'` prints `0` | Heph |
| B3 | Pod sweep that fails on 0 pairs (same branch as B1), and the `pqc-probe` DaemonSet back in `pqc-test`: `kubectl apply -f hack/ops/pqc-cilium-probe.yaml`, by day | `pqc-cilium-check.sh sweep` says `pairs=30 ok=30` | Heph |
| B4 | `track-f-step.sh --dry-run F4 --from v1.35.12 --to v1.36.8` on the Mini, in the attended session (it calls `talosctl`; the unattended run may not) | Exit 0; one WARN on talenv is expected | Heph |
| B5 | Cilium pre-flight, "Required" in the upgrade guide [S1]: §4.0 | `All CCNPs and CNPs valid!` from the 1.20.6 validator, image on six nodes, pre-flight removed | Heph, daytime |
| B6 | Rehearsal of §4.3 item 8 and §5.4 on today's cluster | Every refusal and every allowed case as written there. These commands are written from the manifests, not yet run | Heph |
| B7 | The session can do its own steps: its permission check allows every write named below, tried where a harmless form exists (`--dry-run=server`) | Written on the card. A denial is solved before the night, never around it in the night | Heph, Larry |
| B8 | P1, P2 and the two revert branches exist (§4.1); the talenv PR and its revert branch too (§5.1) | P1 and talenv PR green | Heph |
| B9 | Argus is on hand 01:30 to 04:00 in both nights, for P2 and for a revert | Named on the card | Larry |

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
| C3 | L7 and DNS proxy runs in the agent and restarts: connections through it break and reconnect | **YES, seconds per node** | `helmrelease.yaml:62-63` (Envoy inside the agent). Some network policies have DNS or HTTP rules; pods with `toFQDNs` lose name lookups while their agent restarts |
| C4 | `CiliumLoadBalancerIPPool` v2alpha1 deprecated | Warning only | `networks.yaml:2`. `v2` is already the stored version in 1.19.8 and v2alpha1 is still served in 1.20.6. Change it in daytime after both nights, not in the night. Lines 11 and headscale `l2-policy.yaml:6` stay: `CiliumL2AnnouncementPolicy` has only v2alpha1 |
| C5 | `CiliumNodeConfig` v2alpha1 "removed" | No | None in git. The CRD of 1.20.6 still serves it. No CRD version that 1.19.8 stores is dropped in 1.20.6 (all CRDs compared), so no stored-version trap |
| C6 | `kafka`, `l7`, `l7proto` rules removed | No | 0 in the live policies and in git |
| C7 | `toServices` with `toPorts` now denies when the service is missing | No | 0 uses |
| C8 | Policy without `spec` refused | No | 0; all policies Valid on 1.19.8. The 1.20.6 verdict comes from B5 |
| C9 | With `socketLB.hostNamespaceOnly: true`, pod traffic to a NodePort is balanced at the pod, so policies must allow the backend | Setting yes, use no | `helmrelease.yaml:152-154`. No manifest points a pod at one of our NodePorts; spegel's 30021 is used by containerd on the host |
| C10 | Gateway API 1.6.1 minimum, TLSRoute | No | We use Envoy Gateway; Cilium's gateway is off, no TLSRoute |
| C11 | `encryption.ipsec.interface`, `encryptedOverlay`, old strict mode removed | No | `helmrelease.yaml:55-59` sets only `secretName` |
| C12 | CNI config version 1.0.0 | No | No custom CNI config; `cni.exclusive: false` stays |
| C13 | `upgradeCompatibility` | No | Not set; the 1.20.6 chart has no switch above 1.18, so setting it changes nothing |
| C14 | Mutual auth, Cluster Mesh, BGP, Azure, ENI, certgen in cronJob mode | No | Not used |
| C15 | Metrics removed or with new labels | No | No rule or dashboard of ours uses them |

Our own setting, not a Cilium change: a default patch in `kubernetes/main/cluster/cluster-apps.yaml` gives every HelmRelease
`upgrade.remediation: {retries: 2}`, and it is applied after git's own HelmRelease, so `retries` in `helmrelease.yaml` (and in P1) has no
effect (measured 22-12: git said 3, the live object said 2). A failed upgrade would be tried again twice, each up to 15 minutes. That is not
wanted at night. A second entry in `cluster-apps.yaml`, for the `cilium` Kustomization only, sets `retries: 0` with
`remediateLastFailure: true` (one try, then one automatic rollback [S7]). It is merged by day, before the night; it changes no chart and no
value, so no agent restarts (derived). After both nights the entry goes out again (daytime), together with the list of §7.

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
| K10 | ValidatingAdmissionPolicy: we have 13 in git, 11 with `failurePolicy: Fail` (mypka 8, family-ai 2, devtenant 1; the two NFS ones only audit) | No removed API and no breaking change found in the changelog. A fault would refuse good objects or let bad ones in | Tested after the minor: §5.4 |
| K11 | Urgent note for 1.36.7 on user namespaces (`hostUsers: false`) | Derived: no | Used once: `dispatcharr/dispatcharr/app/helmrelease.yaml:127`. No own ID range known in our Talos config. After the minor: that pod Ready, and Ready again after one restart |

Rest of the platform against 1.36: cert-manager 1.21 (1.33 to 1.36), Envoy Gateway 1.10 (1.34 to 1.37), External Secrets 2.15 (tested 1.37), Rook
1.21 (1.32 to 1.37), CNPG 1.30 (1.34 to 1.36), Flux 2.9 (1.34 to 1.36), metrics-server 0.8 (1.31 and up): all fine by their own pages [S6].
Not read: VolSync 0.13, OpenEBS 4.4, spegel 0.6, Intel device plugins 0.35, node-feature-discovery 0.18, kube-prometheus-stack 78.5. No removed
API is used by any client (measured), so the risk is low; Heph reads them before 28-12.

## 4. Night 1: Cilium, Tuesday 29-12, 02:00 to 04:00

Pasting blocks from this document into zsh: type `setopt interactivecomments` once in that shell first. Without it zsh takes the text after a
`#` as arguments, and the command fails or does something else.

### 4.0 Pre-flight (B5, daytime before 28-12)

```bash
helm template cilium-preflight oci://quay.io/cilium/charts/cilium --version 1.20.6 --namespace kube-system \
  --set preflight.enabled=true --set agent=false --set operator.enabled=false \
  --set k8sServiceHost=127.0.0.1 --set k8sServicePort=7445 > preflight.yaml
kubectl get -f preflight.yaml --ignore-not-found -o name      # MUST print nothing
kubectl create -f preflight.yaml
kubectl -n kube-system get ds,deploy | grep pre-flight         # DaemonSet 6 of 6, Deployment 1/1
kubectl -n kube-system logs deploy/cilium-pre-flight-check -c cnp-validator | tail -1
kubectl delete -f preflight.yaml
```

Stop at the third line if it prints any name: the file then holds an object of the live Cilium, and the delete at the end would remove it.
Take that object out of the file first. (Not yet rendered: `helm` was closed to the session that wrote this.) A policy that is not valid: fix it
before the night, else the night moves.

Run by day on 22-12 (measured): all CCNPs and CNPs valid for the 1.20.6 validator, pre-flight on six nodes, removed again; `kubectl get`
printed nothing before the create. Render with our values, 1.19.12 against 1.20.6: no object added or removed; the operator ClusterRole
gains `serviceaccounts` get, list, watch cluster-wide and more rights on Cilium's own kinds (Argus to weigh in the P2 verdict). Run it again
only when a policy changed since.

### 4.1 Step PRs

- **P1**: `ocirepository.yaml` tag `1.19.12`, and `helmrelease.yaml` `upgrade.remediation: {retries: 0, remediateLastFailure: true}`.
- **P2**: tag `1.20.6`, nothing else. P1 and P2 change the same line and the gate squashes, so **P2 cannot be merged as prepared**. After P1 it is
  rebased, which gives a new head, new CI and a new Argus verdict. That time is in the timeline.
- P1 is not done on an earlier day: the owner's yes covers these two nights only.
- Prepared 22-12. P1: PR 407 (`heph/135-p1-cilium-1.19.12`). P2: branch `heph/135-p2-cilium-1.20.6` (no PR; rebuilt as below). Way back:
  `heph/135-revert-p1` and `heph/135-revert-p2`. Night 2: PR 408 (`heph/135-k8s-1.36.8`), way back `heph/135-revert-k8s`.
  **Never merge a `heph/135-revert-*` branch as prepared:** they also carry the step commit, so after the squash merge of
  the step `revert-p1` and `revert-k8s` change nothing and `revert-p2` conflicts. Only the **last** commit goes on current
  main, on a new branch (never a force push).

Way back, after the step is on main. Run in the vdhinfra worktree; take the one line of the step that failed:

```bash
git fetch origin && git switch -c heph/135-back-p1 origin/main && git cherry-pick origin/heph/135-revert-p1
git fetch origin && git switch -c heph/135-back-p2 origin/main && git cherry-pick origin/heph/135-revert-p2
git fetch origin && git switch -c heph/135-back-k8s origin/main && git cherry-pick origin/heph/135-revert-k8s
```

Then always the check, before the PR. First the branch:

```bash
git branch --show-current
```

It must print the `heph/135-back-*` of the line you ran. Another name means `git switch` stopped, for example because that branch already
exists: nothing was cherry-picked and the diff below would be of the branch you happen to be on. Stop, do not open a PR from it.

```bash
git diff --quiet origin/main HEAD && echo "EMPTY OR FAILED: do not open a PR" || git diff --stat origin/main HEAD
```

It must list changed files. `EMPTY OR FAILED` means the cherry-pick did not land or there is nothing to take back: stop and
read `git status`.

Rebase of P2, in its own worktree, after P1 is on main (the conflict is that one line; the result must be a one-line diff):

```bash
git fetch origin && git switch -C <p2-branch> origin/main
sed -i '' 's/tag: 1.19.12/tag: 1.20.6/' kubernetes/main/apps/kube-system/cilium/app/ocirepository.yaml
git diff --stat          # 1 file, 1 insertion, 1 deletion
```

Commit, open as a **new** branch and PR (no force push), wait for CI, then ask Argus for the verdict on that head.
A merge is not yet a roll: `flux-deploy-promote` first moves the `deploy` branch (0.5 to 1 minute).

**Main stays quiet during the steps.** From the first `vooraf` until the last verdict nothing lands on main except the step PRs and their revert: no other merge, also no automatic `ops(log)` commit and no Renovate. Each commit on main puts Flux objects briefly not Ready. The verdict script tolerates a wave after a step only when every object is Ready again within 3 minutes (Cilium's HelmRelease gets no such time); `vooraf` wants all of them Ready.

### 4.2 Timeline

Every step: Heph in the attended session, unless named. "Verdict" = the script of B2 (`vooraf` before a merge, `na` after it) plus what it does
not cover of §4.3. TERUG means §4.4, not "merge the revert PR and wait". Where the script allows a later time than this table, this table wins:
no P2 after 02:40, and at 03:05 the session decides, also when `na` is still running.

| Time | Step | Measure | Stop when |
|---|---|---|---|
| 01:30 | Tell the team "no merges" on the card; night lock on; `kubectl apply -f hack/ops/pqc-cilium-probe.yaml`; live `retries` of the cilium HelmRelease is 0 (B10). P1 on today's main, CI green, Argus GO on its head | `atlas-night-lock.sh` lock present; GO line for that head | No GO or no Argus on hand: no night |
| 02:00 | Pre-check, also the baseline for later | Six nodes Ready; agents 6 of 6; loopback rule `127.0.0.0/8` on all six (tsk-2026-12-21-505); Ceph clean; Flux Ready; home canary green; sweep 30 of 30; §4.3 item 8 as written; no critical alert | Red, or not green by 02:15: no night |
| 02:10 | `track-f-step.sh snapshot pre-cilium` | Exit 0 (readback and `.age` ok) | Red: no night |
| 02:15 | Merge P1 (1.19.12) | HelmRelease `UpgradeSucceeded`; 6 of 6 agents updated and Ready on 1.19.12 | An agent in CrashLoop, two agents not Ready at once, or Helm red: §4.4 row 2 |
| about 02:20 | Verdict; at the same time P2 rebased, CI, Argus | GO; P2 green with a GO on its new head | Red: §4.4 row 3, end of the night |
| **02:40 at the latest** | Merge P2 (1.20.6) | As for P1, on 1.20.6 | **P2 not ready by 02:40: stay on 1.19.12.** That is a good end state; night 2 then moves |
| about 02:45 | Verdict, with 10 minutes quiet | GO | Red: §4.4 row 3 |
| about 03:00 | Restart one agent: `kubectl -n kube-system delete pod -l k8s-app=cilium --field-selector spec.nodeName=vdhclu01node02` | New pod Ready within 3 minutes; loopback rule still there | Red: §4.4 row 3 |
| **03:05** | **Last moment to choose the way back.** Later: only when something at home is really down | | |
| about 03:10 | Verdict once more; night lock off; "done" on the card | GO | |

Why 02:40: with a Helm time-out the clock is 1 minute promote, 15 minutes waiting (`timeout: 15m`), then the rollback, normally about 3 and at most 15
minutes. That ends between 03:00 and 03:11, before the postgres16 backup at 03:30 (02:30 UTC). CI plus Argus for P2 is taken as 15 minutes
(flux-local alone took 2m58s; the rest is an estimate).

Expected effect: a few seconds per node for new traffic; open connections through the L7 proxy break once; LAN addresses may move to another
node. For a short time two nodes can answer for one address (old and new lease name, derived).

### 4.3 Verdict: what must hold

1. DaemonSet cilium 6 updated and 6 Ready, 0 restarts; operator, Hubble relay and UI Ready.
2. `cilium-dbg status` OK and encryption `IPsec` on all six; IPsec error counters not rising over 2 minutes.
3. Sweep 30 of 30 pairs. A **new** pod with a Service on every worker starts within 60 s and answers.
4. DNS from a pod with a `toFQDNs` policy; HTTP through the internal, external, forge and family gateway: no 000 and no 5xx.
5. Every LoadBalancer address answers ARP from the LAN, Home Assistant (.237) and MQTT (.244) first. One lease per service that is **being renewed**.
   An old-name lease that stays behind with a holder but is no longer renewed is not red: note it and delete it in daytime.
6. Home canary (track F §5.1). `probe_success`: no target down longer than 2 minutes that was up before.
7. All Cilium policies Valid, the same number as at 02:00. "Policy denied" drops not above twice the hour before.
8. **Blocks still block.** Same result before and after:

| From | To | Must |
|---|---|---|
| a `pqc-probe` pod in `pqc-test` | 172.16.2.246 port 2049 (NAS, NFS) | fail |
| same pod | 172.16.7.10 port 80 (printer network) | fail |
| same pod | 172.16.2.237 port 8123 (Home Assistant) | open: proves the test itself works |
| a throwaway pod in `mypka`, own ServiceAccount none, no `print3d` label | 172.16.2.237 port 8123 | fail |
| same pod | DNS name in the cluster | answers |

```bash
kubectl -n <ns> exec <pod> -- nc -z -w 3 <ip> <port>; echo $?          # fail = not 0
kubectl -n kube-system exec <cilium pod on the same node> -c cilium-agent -- hubble observe --last 50 --from-pod <ns>/<pod> --verdict DROPPED
```

A failure counts only when Hubble shows "Policy denied" for it; a device that is off also fails. A block that opens is **red**: §4.4 row 3.

Rehearsed on 22-12 (measured): all five rows as in the table, each refusal with "Policy denied by denylist" in Hubble. For rows 4 and 5 no
throwaway pod was made in `mypka`; an existing pod without the `print3d` label served (`teamregie`, container `web`, no `nc` there):

```bash
kubectl -n mypka exec <teamregie pod> -c web -- python3 -c 'import socket; print(socket.getaddrinfo("kubernetes.default.svc.cluster.local",443)[0][4]); socket.create_connection(("172.16.2.237",8123),3)'
```

Good answer: the address is printed, then `TimeoutError`.

Limit of the trial of 22-12: a bare test cluster without network policies, Gateway, Flux, Ceph, CNPG or Home Assistant. It proves the
agent roll and the way back, nothing about items 4, 6, 7 and 8.

#### 4.3.1 What the script covers (B2)

| §4.3 | Script | By hand |
|---|---|---|
| 1 | All of it | - |
| 2 | IPsec keys in use on six nodes; error counters per node against fixed limits and the baseline | `cilium-dbg status`, encryption `IPsec` |
| 3 | Cilium's own health view between all nodes, 12 views | Sweep 30 of 30; new pod with a Service on every worker |
| 4 | Forge over HTTPS, through its probe | DNS with `toFQDNs`; the other gateways |
| 5 | One renewed lease per LoadBalancer service | ARP answer from the LAN, .237 and .244 first |
| 6 | All 14 probes: `vooraf` wants each of them present and up; `na` and `terug` compare with that | Home canary |
| 7 | Policies Valid and the same number; policy drops at most twice the rate at `vooraf`, under 1 per second is never red | - |
| 8 | Nothing | All of it |

The script also reads: six nodes Ready, the Cilium HelmRelease and chart version, all Flux objects, critical alerts and Ceph. By hand as well, every
time it prints them: the loopback rule on every node, the etcd snapshot, the restart of one agent, and `retries: 0` in the step PR.

One command at a time, in `tmux` on the Mini, from a fresh checkout of main. The last line, `UITSLAG`, is the answer:

```bash
hack/ops/cilium-night-verdict.py vooraf --to 1.19.12
hack/ops/cilium-night-verdict.py na --to 1.19.12
hack/ops/cilium-night-verdict.py vooraf --to 1.20.6
hack/ops/cilium-night-verdict.py na --to 1.20.6
```

| Line | When | Good answer |
|---|---|---|
| 1 | 02:00 to 02:15 | GO: merge P1 |
| 2 | Right after the merge of P1 | GO after 6 minutes all green |
| 3 | 02:40 at the latest | GO: merge P2 |
| 4 | Right after the merge of P2 | GO after 10 minutes all green |

Only after §4.4, with the revert merged and Flux resumed: one of these two. Fill in the version that **failed**, not the one you go back to.

```bash
hack/ops/cilium-night-verdict.py terug --to 1.19.12
hack/ops/cilium-night-verdict.py terug --to 1.20.6
```

A way back that worked ends, after 6 minutes all green, with `UITSLAG: STOP the way back worked`. It never says GO: the night ends there.

A GO can name Flux objects that were not Ready in between, with a count. Once is the normal wave after a merge. More than once: look at that object
before the next step. A probe added to or removed from the Probe manifests must also change in `PROBES` in the script; its test compares the two.

### 4.4 Way back

| # | Failed at | Way back, by Heph in the session | Time until traffic is right |
|---|---|---|---|
| 1 | Before the merge of P1 | Nothing to undo; lock off | 0 |
| 2 | Helm itself is red (time-out or error) | Helm rolls back once by itself; wait for it, do not interfere. Then the git revert below | Error: about 5 min. **Time-out: 15 min waiting plus 3 to 15 min rollback** |
| 3 | Helm is green, the verdict is red | Helm does nothing now. By hand: the block below | 5 min, at most 15 |
| 4 | One agent stays down | Delete that pod once. Then reboot that node only (`talosctl reboot`; never node01 or node03 before row 3 was tried: postgres16 primary and Home Assistant) | 5 to 10 min |
| 5 | Helm cannot be used | Emergency only: `kubectl -n kube-system rollout undo ds/cilium` and `deploy/cilium-operator`. Puts back only the pods; ConfigMap and RBAC stay at the new version (derived), so row 3 or the git revert must follow the same night | 3 to 5 min |

```bash
flux suspend hr cilium -n kube-system
helm -n kube-system history cilium | tail -4
helm -n kube-system rollback cilium <revision> --wait --timeout 15m
kubectl -n kube-system rollout status ds/cilium --timeout=300s
```

The first line stops Flux from putting the new version back. The second shows the last good revision; fill that in on the third.

Always one step back: 1.20.6 to 1.19.12, 1.19.12 to 1.19.8. The trial went back with the older chart (`helm upgrade`), not with `helm rollback`; on
production neither was done.

**Git revert, after row 2, 3 or 5.** New branch with the cherry-pick and the check of §4.1, PR, CI, Argus GO on that head (cilium is a sensitive path), merge: 15 to 20
minutes. The house already runs on the old version meanwhile, so this may end after 03:30. Then `flux resume hr cilium -n kube-system` and the verdict
once more. Never resume before the revert is on the `deploy` branch. Git or Flux out of reach: leave it suspended, revert in the morning.

The API address (`127.0.0.1:7445`, KubePrism) does not depend on Cilium, so `kubectl` keeps working from the Mini. The etcd snapshot is not a way
back for Cilium.

## 5. Night 2: Kubernetes 1.36.8, Wednesday 30-12, 02:00 to 04:00

Start only if: night 1 ended on **1.20.6** and stayed green all day (no new critical alert, no rising IPsec errors, no agent restarts); B4 and B6
done; Argus GO on the talenv PR; attended session from start to end. On Cilium 1.19 this night does **not** happen (tested to 1.35
only). The wrapper does not check that; Heph does.

### 5.1 Step PR

`kubernetes/main/talos/talenv.yaml`: `kubernetesVersion: v1.36.8`. This commit is the step (track F §2). Merging it starts a Flux wave of a few minutes;
the wrapper waits up to 10 minutes for it.

### 5.2 Timeline

Every step: Heph in the attended session.

| Time | Step | Measure | Stop when |
|---|---|---|---|
| 01:30 | "No merges" on the card. Agents 6 of 6 on 1.20.6; loopback rule on six nodes; §5.4 before-run | As written | Red: no night, talenv PR stays open |
| 01:45 | Merge the talenv PR | On origin/main | |
| 02:00 | On the Mini, in `tmux`, from a fresh checkout of main: `caffeinate -i hack/ops/track-f-step.sh F4 --from v1.35.12 --to v1.36.8` (pre-check, lock, snapshot) | Exit code; snapshot readback and `.age` ok | **Exit 3 or 6: nothing changed. Revert the talenv commit the same night** (PR, CI, verdict where the gate asks it: 10 to 20 min), else the next `apply-config` upgrades by accident |
| about 02:10 | `upgrade-k8s`: control plane node by node, then the kubelets | Log | **No way back from the first kube-apiserver on 1.36** |
| about 02:20 | Post-check by the wrapper (track F §5.2) | Six kubelets and all control-plane pods on 1.36.8, `/readyz`, etcd 3 of 3, canary, Flux | Red: the wrapper runs `upgrade-k8s` once more, then halts (exit 5), keeps the lock and undoes nothing: §5.3 |
| about 02:35 | New pod with a Ceph volume on every worker; §4.3 items 3, 4, 5 and 8; §5.4; dispatcharr Ready; External Secrets Ready count as before; one CNPG backup completed | All green | Red: §5.3 |
| 03:00 | "Done" on the card | Exit 0, lock off | |
| Morning | Then, not earlier, the snapshot retention script (track F §9) | | |

The patch run of 20-12 took 7 minutes for the same path. The minor took place only on the test cluster (2 of 2013 probes failed).

### 5.3 Way back, said plainly

| Until | Way back | Time |
|---|---|---|
| Before the first 1.36 API server | Revert the talenv commit (cherry-pick and check of §4.1, line `k8s`). Nothing else changed | 10 to 20 min |
| **From the first 1.36 API server on** | **None that is automatic or gentle.** `upgrade-k8s` refuses 1.36 to 1.35. Only the etcd restore of track F §6.1, by hand; all cluster changes since the snapshot are lost. Practised only on a test cluster without Flux, Ceph, CNPG or Home Assistant | API back after about 2 min there; for production no time is known, count on more than an hour |
| After the reset in the etcd restore | None. The only copy of the present state is the one from step 4 there | |

The first answer to trouble is **forward**: run `upgrade-k8s` again (Sidero: safe to restart). Control plane 1.36 with kubelets 1.35 is a supported mix and
pods keep running, so a halt can wait until morning.

**The API stays away in the night.** Fixed beforehand:

1. Until 04:00: forward only, with the session's own diagnosis. No restore.
2. After 04:00 with the home canary green: leave it. Running pods keep running; nothing new starts, so touch no node and no pod.
3. The restore needs the owner to know first. If he is awake in the session, ask there. If not, no sound and no vibration: he gets it at 07:00 as the first
   message, with the restore ready to start. This also holds when the canary is red: that longer outage is the accepted risk.
4. No script ever starts the restore. That night it needs no key of the owner.

### 5.4 Admission rules still refuse and still allow

Before (01:30) and after the minor. All with `--dry-run=server`: nothing is stored. A refusal counts only with the text shown; a refusal by RBAC or
PodSecurity proves nothing.

| Boundary | Must be refused, with | Must be allowed |
|---|---|---|
| mypka | `kubectl -n mypka create service loadbalancer vap-proof --tcp=80:80 --dry-run=server`: "only Services of type ClusterIP" | block 1 |
| family-ai | block 2 with `labels`: "may not change pod labels" | block 2 with `annotations` |
| devtenant | block 3 with the Secret: "devtenant-ops-token-guard" | block 3 without `envFrom` |

```bash
# 1
kubectl -n mypka create service clusterip vap-proof --tcp=80:80 --dry-run=client -o json \
  | jq '.spec.selector={"app.kubernetes.io/name":"vap-proof"}' | kubectl create --dry-run=server -f -
# 2: as the refresh account; the group only takes RBAC out of the way
AS="--as=system:serviceaccount:family-ai:huiswerk-refresh --as-group=system:masters"
kubectl -n family-ai patch deploy kennisdienst $AS --dry-run=server -p '{"spec":{"template":{"metadata":{"labels":{"vap-proof":"x"}}}}}'
kubectl -n family-ai patch deploy kennisdienst $AS --dry-run=server \
  -p '{"spec":{"template":{"metadata":{"annotations":{"kubectl.kubernetes.io/restartedAt":"2026-12-30T02:30:00Z"}}}}}'
# 3: a Job, because PodSecurity only warns on Jobs
kubectl -n devtenant-build create job vap-proof --image=busybox:1.37 --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].envFrom=[{"secretRef":{"name":"devtenant-ops-write-token"}}]' \
  | kubectl create --as=system:serviceaccount:devtenant:vap-proof --as-group=system:masters --dry-run=server -f -
```

Run in bash. All six cases behaved as in the table on 22-12, on 1.35.12 (measured). A rule that lets the bad object through, or refuses the good one: red, §5.3 (forward: fix the rule in git).

## 6. Who does what

- **Heph, attended laptop session:** every write. Commands run on the Mini inside `tmux`, so a lost laptop connection does not stop a step.
- **Argus:** verdict on each final head, and on a revert PR.
- **Unattended team run:** nothing in these nights; it merges nothing from 01:30 until the session writes "done" on the card.
- **Messages:** no sound or vibration before 07:00, also when it fails (AGR-074).
- **Day after:** Heph reads evidence, alerts and `probe_success` and puts one line on the card.

## 7. After both nights (daytime)

`networks.yaml:2` to `cilium.io/v2`; `retries: 3` back; the whole probe file of B3 away, namespace and DaemonSet (`kubectl delete -f hack/ops/pqc-cilium-probe.yaml`); the kubectl 1.33.4 image; comments that name "Cilium v1.19";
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
