# Track F: cluster update plan (F2 to F6), dated per step

- Card: tsk-2026-12-06-301. Source plan: `plan-home-os-repo-modernisering-v2.md` §5 track F and binding §9 point 9 and 12.
- Owner decision: update the cluster first (11-12, relayed by Larry 211902).
- Status: **plan only, read-only**. Nothing in this document has been executed. Every step is a separate change
  with its own change-log line.
- Measured: 2026-12-12 03:35 to 03:40 UTC from the Mini (kubectl, talosctl read-only, GitHub API, docs.siderolabs.com).
- Author: Heph (k8s-engineer).

## Revision 2026-12-22

The owner agreed to earlier nights: F4-pre (Cilium 1.20) on 29-12 and F4a (Kubernetes 1.36.8) on 30-12-2026, 02:00 to 04:00. These replace
14-01 and 19-01 below. Flux 2.9 supports Kubernetes 1.36 by its own release notes, so F5a and F6 no longer have to go first; F5a stays
required before F4b. Run of show: `docs/runbooks/cilium-1.20-and-k8s-1.36-nights.md`.

## Revision 2026-12-14

F2 stopped on 14-12 at the pre-check: the age public key for the etcd snapshot encryption is missing (it can only be made on the owner's MacBook, earliest Thu 17-12 evening). Every step takes a snapshot, so the key gates all of track F. New dates below (agreed with Larry 070713); F3.3 (Talos 1.15.x) is new. If F2 or F3.0 goes red, F3.0 moves to after the holiday freeze. Dependencies unchanged: F3 before F4; Cilium 1.20 (F4-pre) before F4a; F5a before F4b.

## 0. Summary

| Step | What | Date / slot (local time) | Risk | Automatic rollback |
|---|---|---|---|---|
| prep | wrapper script + canary, test-cluster rehearsal (snapshot restore, `upgrade-k8s --dry-run`), `talhelper genconfig` for 1.12.12/1.13.13/1.14.8 | Sat 12-12 day (no production) | none | n/a |
| F2 | Kubernetes v1.35.3 to v1.35.12 (`upgrade-k8s`, all nodes' kubelets) | night Fri 18 to Sat 19-12 01:00-03:00 (fallback: night Sat 19 to Sun 20-12) | high | `upgrade-k8s --to 1.35.3` + talenv revert (patch level, no etcd restore) |
| F3.0 day | Talos v1.12.6 to v1.12.12: node02, master01, master02, master03 | Mon 21-12 10:00-14:00 | high | `talosctl rollback` on the node |
| F3.0 night | Talos v1.12.12: node01 (CNPG switchover first), node03 | Tue 22-12 01:00-04:00 | high | `talosctl rollback` on the node |
| F6 | `cluster-secrets` under Flux (SOPS decryption on the flux-system KS) | Wed 06-01-2027 14:00-15:00 | high | git revert; old Secret restored from pre-step copy |
| F3.1 day | Talos to v1.13.14: node02 + 3 CP. **Done 21-12** (Sander brought it forward, 08:50) | Mon 21-12 | high | `talosctl rollback` |
| F3.1 night | Talos v1.13.14: node01, node03. **Done 21-12** (by day, approved) | Mon 21-12 | high | `talosctl rollback` |
| F3.2 day | Talos to v1.14.8: node02 + 3 CP (etcd 3.6 to 3.7, see §5.4). **Done 21-12** (etcd 3.7.4, cluster version 3.7) | Mon 21-12 | high | `talosctl rollback` until the 3rd CP; after that etcd restore (manual) |
| F3.2 night | Talos v1.14.8: node01, node03. **Done 21-12** | Mon 21-12 | high | `talosctl rollback` |
| F3.3 day (new) | Talos to v1.15.x: node02 + 3 CP. Only if 1.15.x is released at least 14 days and the upgrade path 1.14.8 to 1.15 and the image factory schematic are confirmed (to be verified; Talos 1.14 loses community support when 1.15.0 ships, around 27-12) | Mon 11-01-2027 10:00-14:00 | high | `talosctl rollback` |
| F3.3 night (new) | Talos v1.15.x: node01, node03 | Tue 12-01-2027 01:00-04:00 | high | `talosctl rollback` |
| (pause) | withdrawn by the owner on 22-12: no date stop (was: 23-12 to 03-01, decision 12-12) | | | |
| F5a | Flux v2.9.6 to v2.10.2, flux-operator 0.62.1 to 0.64.1 (needs F1) | Wed 13-01-2027 14:00-15:00 | high | HelmRelease remediation + git revert |
| F4-pre | Cilium 1.19.8 to 1.20.x (k8s 1.36 needs it, §2.3) | night Thu 14-01-2027 01:00-03:00 | high | HelmRelease remediation + git revert |
| F4a | Kubernetes v1.35.12 to v1.36.8 | night Tue 19-01-2027 01:00-03:00 | high | halt automatically; etcd restore is manual (§6.4) |
| F5b | app-template 3.7.3/4.6.2 to 5.x per app; `it-tools` done 2026-12-21, rest per [[app-template-3-to-5]] (`docs/runbooks/app-template-3-to-5.md`) | `it-tools` done; rest from 04-01-2027 (planned date; no date stop since 22-12), day; home-automation apps 01:00-06:00 | medium | HelmRelease remediation + git revert per app |
| F5c | weave-gitops to Flux Operator web UI | DONE 2026-12-21 (PR 170 UI behind Authelia, then weave-gitops removed), slot no longer needed | medium (new service) | git revert |
| F4b | Kubernetes v1.36.8 to v1.37.x | first Wed night 01:00-03:00 after Cilium 1.21 GA + 7 days, target before 15-02-2027 | high | as F4a |

One production step at a time (ops lock `cluster-track-f`). Sun 13-12 has no production step: the Mini (operator
box, snapshot store and canary runner) gets macOS 27 at 10:00.

## 1. Current versions (measured 2026-12-12 ~03:36 UTC)

| Component | Version | How measured |
|---|---|---|
| Talos, all 6 nodes | **v1.12.6** (`osImage Talos (v1.12.6)`, server tag v1.12.6) | `kubectl get nodes -o custom-columns=...osImage`; `talosctl -n 172.16.2.84 version` |
| Kubernetes | **v1.35.3** (server, all 6 kubelets) | `kubectl version`; nodeInfo.kubeletVersion |
| containerd | 2.1.6 | nodeInfo.containerRuntimeVersion |
| etcd | 3.6.8 (storage 3.6.0), 3 members, one leader, raft index equal, DB 265-286 MB | `talosctl -n .84,.85,.86 etcd status` |
| etcd image | **not pinned** in the machine config (Talos default per version) | live machineconfig, image fields only |
| Installer in live config | `factory.talos.dev/installer/4b3cd373…cdb0:v1.12.6` | live machineconfig `.machine.install.image` |
| Schematic `4b3cd373…cdb0` | `siderolabs/i915`, `siderolabs/intel-ucode` | `GET factory.talos.dev/schematics/<id>` |
| Git `talenv.yaml` | talosVersion v1.12.6, kubernetesVersion v1.35.3 (matches live) | file |
| talosctl client (mise) | **v1.14.4** (newer than every node; warns "server older than client") | `talosctl version --client` |
| kubectl client (mise) | 1.37.1 (skew warning against a 1.35 server) | `kubectl version` |
| talhelper (mise) | 3.1.17 | `.mise.toml` |
| Flux | **v2.9.6** (helm-controller 1.6.5, kustomize/source 1.9.6, notification 1.9.4); FluxInstance `distribution.version: 2.9.x` | `flux version`; FluxInstance |
| flux-operator / flux-instance charts | **0.62.1** | HelmRelease history |
| weave-gitops | chart 4.0.36, app v0.38.0, deployed 251 days ago | HelmRelease history |
| app-template | **30 HelmReleases on 3.7.3** (HelmRepository `bjw-s`), **7 on 4.6.2** (shared OCIRepository in `components/app-template`) | `kubectl get hr -A` chart refs |
| cluster-secrets | **managed by hand.** Last writer `curl` (Update) 2026-04-07; created 2026-04-04. `kubernetes/main/cluster/kustomization.yaml` excludes `cluster-secrets.sops.yaml` on purpose (flux-system KS has no SOPS decryption). Repo and live: same 3 key names, all 3 value hashes equal (compared as sha256 prefixes, no value shown): **no drift** | `kubectl ... managedFields`; key-name diff; hash compare |
| Cilium | 1.19.8 | HelmRelease |
| Rook / Ceph | operator v1.21.2, cluster chart 1.21.2; HEALTH_OK, 3 mons quorum, 3 OSDs up/in, 81 PGs active+clean | `ceph status`, `ceph osd tree` |
| CNPG | operator 1.30.2; `postgres16` 3/3, healthy | cluster status |
| Flux objects | all Kustomizations and HelmReleases Ready | `kubectl get ks,hr -A` filtered on not-True: empty |
| Backups | CNPG daily `postgres16-daily-20261212023000` completed; oldest VolSync lastSync 2026-12-12T02:45Z | `kubectl get backups`, `replicationsources` |

### 1.1 Where the home workloads run (measured; re-measure at the start of every node step)

| Node | Role | Home-relevant pods | Slot class |
|---|---|---|---|
| vdhclu01node01 (.81) | worker, osd.1 | **postgres16 primary**, mosquitto (z2m broker), ntfy | **night** |
| vdhclu01node02 (.82) | worker, osd.0 | postgres16 replicas -1 and -3, esphome, music-assistant | **day** (no HA, no z2m) |
| vdhclu01node03 (.83) | worker, osd.2 | **home-assistant, zigbee2mqtt, zwave-js-ui (pinned: Aeotec USB label), NUT (UPS USB)** | **night** |
| vdhclu01master01-03 (.84-.86) | control plane, etcd | none from home-automation | **day** |

- HA, zigbee2mqtt and mosquitto have no affinity: they move with the scheduler. zigbee2mqtt uses a network
  coordinator (`tcp://`), so it is not node-bound; zwave-js-ui is (nodeSelector `aeotec...zwave=true`).
- Rule: the class above is a default. At step start the wrapper re-reads placement. If HA, zigbee2mqtt, mosquitto,
  zwave-js-ui or the CNPG primary sits on a "day" node, that node moves to the next night slot.

## 2. Support matrix (Sidero and dependencies)

Sources, read 2026-12-12 03:37 UTC:
- `https://docs.siderolabs.com/talos/v1.13/getting-started/support-matrix` and `.../v1.14/...`
- `https://docs.siderolabs.com/talos/v1.14/configure-your-talos-cluster/lifecycle-management/upgrading-talos.md`
- `https://docs.siderolabs.com/kubernetes-guides/advanced-guides/upgrading-kubernetes.md`
- GitHub releases API: siderolabs/talos, kubernetes/kubernetes, fluxcd/flux2, controlplaneio-fluxcd/flux-operator,
  bjw-s-labs/helm-charts, cilium/cilium; Cilium `Documentation/network/kubernetes/compatibility.rst` (v1.19, v1.20,
  main); Rook `release-1.21` prerequisites; endoflife.date (kubernetes, cilium).

### 2.1 Talos to Kubernetes

| Talos | Released | Kubernetes supported | End of community support | Latest patch (date) |
|---|---|---|---|---|
| 1.12 | 2025-12-22 | 1.35, 1.34, 1.33, 1.32, 1.31, 1.30 | at 1.13.0 (2026-04-27): **EOL now** | v1.12.12 (2026-09-04) |
| 1.13 | 2026-04-27 | **1.36**, 1.35, 1.34, 1.33, 1.32, 1.31 | at 1.14.0 (2026-08-27): **EOL now** | v1.13.13 (2026-11-26) |
| 1.14 | 2026-08-27 | **1.37**, 1.36, 1.35, 1.34, 1.33 | at 1.15.0 ("2026-12-27, TBD") | v1.14.8 (2026-12-09) |
| 1.15 | v1.15.0-rc.0 on 2026-12-09 | matrix not published yet | | |

Consequences:
- Kubernetes 1.37 needs Talos 1.14. Kubernetes 1.36 needs Talos 1.13 or 1.14. So F3 (to 1.14) goes before F4.
- Talos 1.14 itself loses community support when 1.15.0 ships (around 27-12). **F3.3 (Talos 1.15.x)** follows F3.2
  (Mon 11-01 / Tue 12-01-2027), provided 1.15.x is released at least 14 days and the path 1.14.8 to 1.15 and the
  image factory schematic are confirmed (to be verified). The 1.15 matrix is not published yet: whether Talos 1.15
  supports Kubernetes 1.36 and 1.37 is **to be verified**; F4a and F4b stay valid on Talos 1.14 (§2.1), so F3.3 is
  not a prerequisite for them.

### 2.2 Upgrade paths and minimums

- Talos: "migration is only tested between adjacent minor releases ... always upgrade to the latest patch release
  of all intermediate minor releases", and the example starts with "upgrade from 1.0 to latest patch of 1.0". Path:
  **1.12.6 to 1.12.12 to 1.13.13 to 1.14.8**. This adds F3.0, which the old runbook skipped.
- Talos 1.14: `ghcr.io/siderolabs/installer` is no longer published; installers come from the Image Factory as
  `factory.talos.dev/metal-installer/<schematic>:<version>`. Measured for our schematic: `installer/` and
  `metal-installer/` both return 200 for v1.12.12, v1.13.13 and v1.14.8. We switch to `metal-installer/` in F3.0.
- Talos 1.14 deprecates many `v1alpha1` fields (split into Kube*Config documents). They still work; a config that
  sets both old and new is rejected. talhelper 3.1.17 must render 1.14 cleanly (prep check).
- Talos protects etcd: it refuses to upgrade a CP node when that would lose quorum, and upgrades one CP at a time.
- Kubernetes: `talosctl upgrade-k8s` moves one minor at a time (1.35 to 1.36 to 1.37). Since Talos/talosctl 1.13 it
  applies manifests with server-side apply and **prunes** objects in its inventory
  (`kube-system/talos-bootstrap-manifests-inventory`; measured: does not exist yet). We disable CoreDNS and
  kube-proxy in Talos and run CoreDNS via Helm (measured: `coredns` managed by Helm). So every `upgrade-k8s` starts
  with `--dry-run`, and the real run uses `--manifests-no-prune` unless the dry run lists zero prunes.
- After `upgrade-k8s` the live machine config carries the new component images. **`talenv.yaml` must be bumped and
  rendered in the same change**, or a later `apply-node` downgrades kubelet and control plane (Sidero:
  "re-applying those stale files later could unintentionally downgrade components").
- Kubernetes EOL (endoflife.date): 1.35 on **2027-02-28**, 1.36 on 2027-06-28, 1.37 on 2027-10-28. Latest patches on
  2026-12-09: 1.35.12, 1.36.8, 1.37.4.
- etcd moves with Talos because it is not pinned: Talos 1.13.13 ships etcd v3.6.14, Talos 1.14.8 ships **v3.7.4**.

### 2.3 Other components against Kubernetes 1.36 and 1.37

| Component | Live | k8s range (source) | Needed for F4 |
|---|---|---|---|
| Cilium | 1.19.8 | 1.19: 1.32-1.35; 1.20: 1.33-1.36; main (1.21): 1.34-1.37. 1.21 only pre-release (v1.21.0-pre.5, 2026-12-03) | **1.20.x before F4a; 1.21 GA before F4b** |
| Rook | v1.21.2 | 1.32-1.37 (release-1.21 prerequisites) | nothing |
| Flux | 2.9.6 | 2.10: 1.35 >= 1.35.2, 1.36 >= 1.36.1, 1.37 >= 1.37.0 | **F5a (2.10) before F4b** |
| CNPG, cert-manager, envoy-gateway, external-secrets, VolSync, OpenEBS, kube-prometheus-stack, spegel, metrics-server | see §1 | **not yet read** | read in F4 prep; any "not supported" blocks that minor |

F4b therefore waits for Cilium 1.21 GA. If it is not out by about 10-02-2027, F4b moves past 28-02-2027. That is
safe: the 28-02 deadline concerns 1.35, and F4a takes us to 1.36 (supported to 2027-06-28).

## 3. Common machinery for every step

### 3.1 Wrapper (to write in prep; Argus reviews it once as a new runbook/guard)

`hack/ops/track-f-step.sh <step> <node|cluster>` does, in order, and logs one change line per action through
`opslog.sh`:
1. take the ops lock `cluster-track-f` (one production step at a time);
2. pre-flight gate (§3.3); abort with no change if red;
3. etcd snapshot (§3.2), then a VolSync manual trigger for home-assistant, zigbee2mqtt, zwave-js-ui, mosquitto,
   node-red and esphome, and wait for `lastSyncTime` newer than the step start (state is involved);
4. the action;
5. post-check with timeouts (§3.4); on a trigger, the rollback for that step (§4-§8);
6. write evidence to `~/backups/vdhinfra-private-20261206/ops/evidence/tsk-2026-12-06-301/track-f-<step>-<node>-<UTC stamp>.txt` (write-once names, private: Argus C3);
7. release the lock.

The wrapper runs on the Mini with `TALOSCONFIG=kubernetes/main/talosconfig`. Measured today: the Mini reaches the
Talos API on :50000 (`talosctl version` and `etcd status` answered), so the old runbook's "agent cannot reach :50000"
no longer holds. Night runs are silent (AGR-074): ntfy priority low, no sound 23:00-07:00; the morning digest carries
the result.

### 3.2 etcd snapshot before every step

```bash
TS=$(date -u +%Y%m%dT%H%M%SZ)
DIR=/Users/sheijden/Code/homelab-migration/config/talos-backups   # 0700, outside the repo, existing convention
talosctl -n 172.16.2.84 etcd snapshot "$DIR/etcd-track-f-<step>-$TS.db"
chmod 600 "$DIR/etcd-track-f-<step>-$TS.db"
# gate: size > 200 MB (DB is ~270 MB today) and the snapshot status reads OK
#   (etcdutl snapshot status via the etcd image, or talosctl etcd status before and after)
cp kubernetes/main/talos/clusterconfig/*.yaml "$DIR/render-<step>-$TS/"       # rendered configs, 0600
```

The snapshot holds every Secret in the cluster. It never goes into a repo, is never uploaded and is never printed.
A second copy goes to the NAS backup share only if that path is already encrypted (to confirm in prep; otherwise
the Mini copy only).

### 3.3 Pre-flight gate (abort with no change if any is red)

- Ceph `HEALTH_OK` (or only the known chronic BLUESTORE_SLOW_OP_ALERT), `81 pgs: 81 active+clean`, 3 OSDs up/in,
  3 mons in quorum.
- 6 nodes Ready, all on the expected Talos and kubelet version for this point in the plan.
- etcd: 3 members healthy, one leader, equal raft index.
- Flux: no Kustomization or HelmRelease with Ready != True.
- CNPG `postgres16` healthy, readyInstances = instances; last daily backup under 24 h.
- VolSync: no ReplicationSource older than 26 h.
- Factory installer for the target returns 200.
- Home canary green (§3.5).
- Placement re-read (§1.1) matches the slot class.

### 3.4 Post-check timeouts and rollback triggers (Talos node steps)

| Check after `talosctl upgrade` returns | Timeout | On timeout |
|---|---|---|
| node Ready and `talosctl version` = target | 15 min | **`talosctl -n <ip> rollback`**, then the same check against the old version (15 min); if that fails too: stop, incident, DR §B.3 (manual) |
| worker: its OSD `up` | 15 min after Ready | `talosctl rollback` on that node |
| worker: Ceph back to 81 active+clean | 60 min, and progress every 15 min | no rollback (a rollback is one more reboot and more backfill). Stop, hold, alert |
| CP: etcd 3/3 healthy, raft index converging; VIP `/readyz` ok | 10 min | `talosctl rollback` on that CP (not for the 3rd CP of F3.2, §5.4) |
| home canary green | 20 min after Ready | `talosctl rollback` if the canary was green before the step and the cause is on this node (pod not scheduled, PVC not attached); else stop and alert |

Hold is always safe: a cluster with mixed Talos patch or minor versions during a rolling upgrade is supported.
Never upgrade a second node while a gate is red.

### 3.5 Home canary (green = all of these)

- HA: `GET https://<HA internal host>/api/` with the existing long-lived token read into a variable, never printed:
  HTTP 200.
- zigbee2mqtt online: retained MQTT topic `zigbee2mqtt/bridge/state` reads `online` (via `mosquitto_sub` in the
  mosquitto pod), and the zigbee2mqtt pod is Ready.
- zwave-js-ui pod Ready (it is down while node03 reboots; that is expected inside the night slot).
- postgres16: `kubectl -n database get cluster postgres16` phase "Cluster in healthy state" and readyInstances =
  instances.
- Flux: `kubectl get ks,hr -A` has no Ready != True.

## 4. F2: Kubernetes v1.35.3 to v1.35.12

- Why: latest 1.35 patch; Flux 2.10 already accepts 1.35.3 (>= 1.35.2), so F2 is hygiene, not a blocker.
- Supported: Talos 1.12 supports 1.35.
- Slot: **night Fri 18 to Sat 19-12 01:00-03:00**, fallback night Sat 19 to Sun 20-12 (touches the kubelet on every node, node01 and node03 included).
- Commands:

```bash
export TALOSCONFIG=$PWD/kubernetes/main/talosconfig
# snapshot §3.2, pre-flight §3.3
talosctl -n 172.16.2.84 upgrade-k8s --from 1.35.3 --to 1.35.12 --dry-run   # evidence; count prunes
talosctl -n 172.16.2.84 upgrade-k8s --from 1.35.3 --to 1.35.12 --manifests-no-prune
# same change: talenv.yaml kubernetesVersion v1.35.12; just main talos generate-config; commit; push to main
```

- Post-check: all 6 kubelets v1.35.12 and Ready (20 min); apiserver/controller-manager/scheduler pods on the 3 CPs
  running v1.35.12; home canary green; Flux Ready.
- Automatic rollback: on a red post-check, `talosctl upgrade-k8s --from 1.35.12 --to 1.35.3 --manifests-no-prune`
  plus `git revert` of the talenv commit. A patch-level downgrade within one minor needs no etcd restore. The plan's
  "previous version in talenv.yaml" alone does nothing to the cluster; the revert must be applied.

## 5. F3: Talos 1.12.6 to 1.13.13 to 1.14.8

### 5.1 Git change per sub-step (before the first node of that sub-step)

- `talenv.yaml`: `talosVersion` to the target; `kubernetesVersion` stays on the value F2 left (v1.35.12).
- `talconfig.yaml` (in F3.0 only): six `talosImageURL` lines from `installer/` to `metal-installer/`, schematic
  unchanged.
- `just main talos generate-config`, check that every rendered `machine.install.image` is
  `factory.talos.dev/metal-installer/4b3cd373…cdb0:<target>`, commit, push to main.

### 5.2 Per node

```bash
# snapshot §3.2, pre-flight §3.3
# node01 only: move the CNPG primary off it first
kubectl cnpg promote postgres16 <replica-pod-on-another-node> -n database   # wait: healthy, primary moved
just main talos apply-node <node>          # config with the new install image; no reboot
talosctl -n <ip> upgrade \
  -i factory.talos.dev/metal-installer/4b3cd373a192c8469e859b7a0cfbed3ecc3577c4a2d346a37b0aeff9cd17cdb0:<target> \
  -m powercycle --timeout=10m              # talosctl 1.14 drains first (--drain default true)
# post-check §3.4
```

Node order within each sub-step: node02 (day, the worker without HA), master01, master02, master03 (day); then
node01 and node03 (night). Ceph 81 active+clean between workers; etcd 3/3 between CPs.

### 5.3 Slots

| Sub-step | Day (10:00-14:00): node02, master01-03 | Night (01:00-04:00): node01, node03 |
|---|---|---|
| F3.0 to v1.12.12 | Mon 21-12 | Tue 22-12 |
| F3.1 to v1.13.14 | **done 21-12** | **done 21-12** |
| F3.2 to v1.14.8 | **done 21-12** | **done 21-12** |
| F3.3 to v1.15.x (new, conditions in §0) | Mon 11-01-2027 | Tue 12-01-2027 |

At least 24 h between sub-steps, so a nightly VolSync and CNPG backup lands on each version.

### 5.4 F3.2: etcd 3.6 to 3.7

Talos 1.14.8 brings etcd v3.7.4. Once all three CPs run 3.7 the cluster version moves to 3.7, and `talosctl
rollback` of a CP to 1.13 (etcd 3.6) is no longer safe. Therefore:
- master01 and master02: automatic `talosctl rollback` as in §3.4;
- master03 (the last one): a red post-check means **halt and alert**, no automatic rollback. Recovery is
  `talosctl bootstrap --recover-from=<F3.2 snapshot>` on one CP. This is manual because it resets etcd and loses
  every cluster write since the snapshot (§9 point 12: "manual, because ...");
- prep option: pin `cluster.etcd.image` to v3.6.14 during F3.2 and move etcd to 3.7 as its own step. Only if
  Talos 1.14 is confirmed to accept etcd 3.6 (release notes or the test cluster). Decision in prep.

### 5.5 Was `docs/runbooks/talos-upgrade-1.13.4.md` (now in `docs/archive/`) still right? No. Twelve deltas

1. Target v1.13.4 is old; latest 1.13 is v1.13.13, and 1.14.8 is the end point.
2. It skips the latest 1.12 patch (v1.12.12) that the Sidero path recommends.
3. There is no etcd snapshot (binding §9.9).
4. There is no automatic rollback trigger or timeout; it relies on a human operator.
5. The node order is built on "CNPG primary on node02". Measured today: primary on node01, and HA, zigbee2mqtt and
   zwave-js-ui on node03. The order must come from a placement read at run time.
6. There is no day/night split.
7. "talosctl client v1.13.4": the client is now v1.14.4.
8. "The sandbox cannot reach :50000": no longer true from the Mini.
9. Approval model ("user approved event + Themis QA") is superseded by AGR-109 plus the per-step Argus verdict
   (§9).
10. `kubectl version --short` no longer exists in kubectl 1.28 and later.
11. **`kubernetesVersion: v1.35.3 UNCHANGED`** in its §2a would downgrade kubelet after F2 on the next `apply-node`.
    The talenv value must follow F2.
12. Its "WD Red backfill" pre-flight note is stale (81/81 active+clean today).

Proposal: archive that runbook in prep and replace it with `docs/runbooks/talos-k8s-upgrade-track-f.md` (version as a
parameter, built on the wrapper). That replacement goes to Argus as the new runbook review.

### 5.6 Result of 21-12 (tsk-2026-12-21-502)

All six nodes run Talos v1.14.8 (measured), Kubernetes v1.35.12, no rollback. Evidence: `ops/evidence/tsk-2026-12-06-301/track-f-F3-*-v1.13.14-*` and `-v1.14.8-*` (private backup tree). Finding: talhelper with `talosVersion: v1.14.8` renders Kube*Config documents that conflicted with the v1alpha1 patches; the `talosContractVersion: v1.13.14` pin bridged that on 21-12. **Patch migration done 21-12 (tsk-2026-12-21-503): pin removed, `talconfig.yaml` takes `talosVersion` directly.** Patches now use the 1.14 documents that talhelper 3.1.17 can decode (KubeAPIServerConfig, KubeControllerManagerConfig, KubeSchedulerConfig, KubeProxyConfig, ResolverConfig, TimeSyncConfig; PodSecurity admission document deleted, as the old `$$patch: delete` did). Still v1alpha1 because talhelper 3.1.17 embeds machinery 1.14.0-alpha.2 and does not register the document (`not registered`): kubelet, kubePrism, kubernetesTalosAPIAccess, coreDNS, allowSchedulingOnControlPlanes, etcd, files. Rendered config is applied on all six nodes (no reboot, workers first, then masters one at a time); `apply-config --dry-run` is 0 diff lines on every node. Two traps found: (1) the 1.14 etcd-encryption document names the secretbox key `key1` and has no identity fallback, while live data sits under `key2`: master01 could not decrypt secrets and was rolled back within 5 minutes; fixed by deleting that document and keeping `cluster.secretboxEncryptionSecret` in v1alpha1, fed from `talenv.sops.yaml` (a sops copy of the talsecret value, must be re-synced if talsecret rotates). (2) a `$patch` key in a patch file must be written `$$patch` (talhelper envsubst). Behaviour changes accepted: kube-apiserver `--anonymous-auth=false` became an authentication-config that allows anonymous only on /livez, /readyz, /healthz; a weekly FilesystemTrimConfig default appears. Follow-up: when talhelper registers the remaining documents, migrate those too (F3.3 may need a newer talhelper).

## 6. F4: Kubernetes 1.35.12 to 1.36.8, then 1.37.x

### 6.1 Prerequisites

- F3 done (Talos 1.14.8 on all nodes).
- **F4-pre, Cilium 1.19.8 to 1.20.x** (1.19 is only tested to 1.35). Night Thu 14-01-2027 01:00-03:00, HelmRelease
  values unchanged unless the 1.20 upgrade notes say otherwise; post-check `cilium status` OK on every node, a pod
  to service and pod to external flow, HTTP 200 through envoy-internal and envoy-external, home canary green.
  Rollback: HelmRelease remediation, plus git revert if remediation does not converge.
- Compatibility of the remaining components (§2.3 last row) read and written down.
- For F4b: F5a (Flux 2.10) done, and Cilium 1.21 GA plus 7 days, rolled out the same way as F4-pre.

### 6.2 Commands

```bash
# snapshot §3.2 (this is THE rollback material for a minor), pre-flight §3.3
talosctl -n 172.16.2.84 upgrade-k8s --from 1.35.12 --to 1.36.8 --dry-run
talosctl -n 172.16.2.84 upgrade-k8s --from 1.35.12 --to 1.36.8 [--manifests-no-prune]
# same change: talenv.yaml kubernetesVersion v1.36.8; generate-config; commit; push to main
# F4b: identical, --from 1.36.8 --to 1.37.<latest patch on the day>
```

### 6.3 Slots

- F4a: **night Tue 19-01-2027 01:00-03:00**.
- F4b: the first Wednesday night 01:00-03:00 that is at least 7 days after Cilium 1.21 GA and its rollout. Target
  before 15-02-2027; if it slips past 28-02-2027, the cluster is still on a supported 1.36.

### 6.4 Rollback triggers

- Automatic, during the run: `upgrade-k8s` exits non-zero, or apiserver `/readyz` fails for 10 min, or a node stays
  NotReady 20 min, or the home canary is red 20 min after the last kubelet. Then the wrapper **halts** (no further
  kubelets), alerts silently at night, keeps the lock.
- First remedy: rerun `upgrade-k8s` (Sidero: "it can be safely restarted to continue the upgrade process from the
  moment of the failure").
- A Kubernetes minor is not rolled back with `talenv.yaml` (binding §9.9). The real rollback is an etcd restore:
  `talosctl bootstrap --recover-from=<pre-step snapshot>` on one CP after resetting etcd on all three, with the CP
  config back on 1.35 (talenv revert, `apply-node` to the 3 CPs), then kubelets back. **Manual, because** it throws
  away every cluster write since the snapshot (including CNPG and VolSync status objects) and takes the API down for
  the duration. It is rehearsed on the test cluster in prep before F4a may start.

## 7. F5: Flux, app-template, Flux Operator UI

- **F5a**, needs F1 (Renovate running again). Flux v2.9.6 to v2.10.2 (`FluxInstance.spec.distribution.version:
  2.10.x`), flux-operator and flux-instance charts 0.62.1 to 0.64.1 (0.65.0 came out 2026-12-10; take it only if it
  is 7 days old on the day). Breaking changes in 2.10: notification Alert/Provider promoted to v1 (no Alert or
  Provider in the repo: grep empty), ImageRepository storage backend default (no image automation in use: to
  re-check). Slot **Wed 13-01-2027 14:00-15:00** (no node reboots). Post-check: `flux version` shows 2.10.2, `flux
  get ks -A` and `flux get hr -A` all Ready, one test commit reconciles from main within 5 min. Rollback:
  HelmRelease remediation; on no convergence `git revert` and Flux reconciles the old version.
- **F5b**, app-template to 5.x (5.4.0 on 2026-12-09). Breaking in common 5.0.0: `rawResources` wrapper key,
  `automountServiceAccountToken` default false, a default unprivileged ServiceAccount, ServiceMonitor `jobLabel`
  default. Order: `tools/it-tools` first (done 2026-12-21, PR 134), then the other apps on HelmRepository 3.7.3 move to the shared
  OCIRepository, then the shared OCIRepository goes 4.6.2 to 5.x. Per app the post-check is its own route returning
  200 (or pod Ready if it has no route). Apps that need the API (`automountServiceAccountToken`) get it set
  explicitly. Home-automation apps (home-assistant, zigbee2mqtt, mosquitto, zwave-js-ui, esphome, node-red) run in
  01:00-06:00, one per night step; the rest by day, one namespace at a time. Start moved from 20-01-2027 to 04-01-2027 (the pause before that date was withdrawn on 22-12-2026); per-app recipe, kinds and checks: `docs/runbooks/app-template-3-to-5.md`.
- **F5c**, weave-gitops (app v0.38.0) to the Flux Operator web UI. New exposed service: route on envoy-internal only,
  auth in front (Authelia), read-only RBAC. Argus reviews it once as a new service. Slot Thu 28-01-2027
  14:00-15:00, then weave-gitops is removed in the same change (HelmRelease removal; nothing is stored in it).

## 8. F6: `cluster-secrets` under Flux

- Today: Secret applied by hand (last writer `curl`, 2026-04-07); the repo file `kubernetes/main/cluster/
  cluster-secrets.sops.yaml` is equal to live (3 keys, hashes equal), but nothing reconciles it.
- Choice: give the root `flux-system` Kustomization SOPS decryption through the FluxInstance
  (`spec.kustomize.patches` on the Kustomization `flux-system`: `decryption.provider: sops`,
  `secretRef: sops-age`), and add `./cluster-secrets.sops.yaml` to `kubernetes/main/cluster/kustomization.yaml`.
  The alternative (ExternalSecret from 1Password) makes the root of variable substitution depend on 1Password
  Connect being up; SOPS has no runtime dependency, so SOPS is preferred.
- Slot: **Wed 06-01-2027 14:00-15:00** (no node touch, between F3.1 and F3.2).
- Before: copy of the live Secret into `config/talos-backups/cluster-secrets-pre-f6-<TS>.yaml` (0600, never printed).
- Post-check: flux-system KS Ready; the Secret's managedFields show kustomize-controller; per key the sha256 prefix
  of live equals the decrypted repo value (printed as "same"/"DIFF" only); every Kustomization that uses postBuild
  substitution stays Ready over 30 min (two cluster-apps intervals).
- Automatic rollback: on any red check `git revert` and reconcile; if the live Secret changed, re-apply the pre-F6
  copy.

## 9. Reviews

The binding regime (AGR-109) has no per-change pre-gate. Atlas's own rule for this track is stricter: one Argus
verdict per F3/F4 step before execution. Combined:

| Review | Covers | When |
|---|---|---|
| Argus, new runbook/guard (once) | `hack/ops/track-f-step.sh`, the canary, `docs/runbooks/talos-k8s-upgrade-track-f.md`, the snapshot storage | prep, before F2 |
| Argus verdict per step (Atlas's absolute) | F2, F3.0, F3.1, F3.2, F4-pre, F4a, F4b | before each step; F3.x covers day and night parts together |
| Argus verdict (high: Flux system, secrets infra) | F5a, F6 | before the step (advised; Atlas decides) |
| Argus, new service (once) | F5c, Flux Operator UI exposure and auth | before F5c |
| none (medium, tests are the gate) | F5b per app | |
| Argus + Themis, final check (once) | plan §5 "Eindcontrole" point 8 | after F4b |

Nothing here involves money, speaking for the owner or deleting the owner's data. The F4 etcd restore and the
weave-gitops removal touch cluster state only.

## 10. Prep (Sat 12-12, no production)

1. Write the wrapper and canary; Argus review.
2. Test cluster (`just test up`): rehearse `etcd snapshot` plus `bootstrap --recover-from`, and `upgrade-k8s
   --dry-run` with the prune list.
3. `talhelper genconfig` with talosVersion v1.12.12, v1.13.13 and v1.14.8: renders without errors or deprecated
   field conflicts (no node contact).
4. Decide the etcd pin for F3.2 (§5.4).
5. Confirm whether the NAS backup share is encrypted for a second snapshot copy.
6. Read the k8s 1.36/1.37 support of the remaining components (§2.3).

— Heph
