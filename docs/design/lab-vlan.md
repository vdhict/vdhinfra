# LAB VLAN: an isolated segment for temporary labs (first tenant: Passkey Point)

- Status: proposed, **revision 2 (2026-10-05, chg-2026-10-05-011)**. Cluster path **(a)** replaces the in-pod `vlan` Phase A of revision 1 (chg-2026-10-05-007). ADR: `docs/adr/0007-lab-vlan.md`
- Requested: prikbord f5a8 (P1), via the myPKA orchestrator. Atlas, 11:52: not executed today; re-plan as (a) for a weekday morning, with node02 first (chg-009/010 `requested` events).
- Author: Daedalus (design-engineer). No production writes were made for this doc.
- Anything not proven live or in source is marked **UNVERIFIED**, and each such item has a test in section 7.

## 1. Context (live facts)

| Fact | Source |
|---|---|
| **UniFi side is built** (A1, chg-2026-10-05-008, executed 11:42-11:48): LAB-VLAN 60, 172.16.6.1/24, DHCP .100-.199, zone `Lab`, 13 user policies (section 3). The family checks did not move. **Isolation E2E is not proven yet** because there is no LAB client. Locks `net.vlan.lab` and `net.firewall.zone.lab` are held | changes.jsonl L1713-1714 |
| **Why rev-1 Phase A cannot work:** Cilium 1.19.4 `vlanFilterMacros` only allows a VID if a VLAN link with that VID exists **in the host netns**, its parent is a Cilium native device, and the VID is in `--vlan-bpf-bypass`. The macro is rendered when the agent starts. An in-pod `vlan` link is never seen, so `bpf_host` returns `DROP_VLAN_FILTERED` on enp89s0 in both directions. Live node03 shows `VLAN_FILTER ... return false` | `ops/evidence/chg-2026-10-05-009/v6-vlan-filter-analysis.txt` |
| Workers have one NIC `enp89s0` (alias `ethSel0`, MTU 1500) and sit on VDHPOESW01 ports 17/18/16 (node01/02/03), with forward=all, so VLAN 60 is already tagged to them. CPs never get LAB | chg-008 after-switch-ports, chg-009 live_facts |
| Talos **v1.12.6**, talhelper **3.1.12**. The live alias `ethSel0` shows that nodes run the **multi-doc network config** (`LinkAliasConfig` + `LinkConfig`). talhelper renders a `networkInterfaces[].vlans` entry as `VLANConfig name: ethSel0.60`, so **the link would not be called enp89s0.60**. An explicit per-node `VLANConfig` patch named `enp89s0.60` renders correctly and passes `talosctl validate --mode metal` | dummy render in the session scratchpad |
| Cilium: `devices` auto-detected (enp2s0/enp89s0), `cni.exclusive: false`, L2 announcements on, live DS `maxUnavailable 2`. **`CiliumL2AnnouncementPolicy l2-policy` has no `interfaces`**, so it announces on every Cilium device | `cilium/app/helmrelease.yaml`, `networks.yaml`, chg-010 planned |
| Cilium 1.19.4 auto-detection skips a link that has **no addresses**, and separately skips one that has **no global unicast route** | `pkg/datapath/linux/devices_controller.go` L635-685 (v1.19.4) |
| Family-critical pods on node02: z2m, postgres16-1, authelia, lldap, family-ai x5. On node03: all Flux controllers, all 4 envoy replicas, cloudflared, cert-manager, ESO + 1P connect, external-dns, zwave-js-ui, postgres16-3 | chg-009 qa_failed (Themis) |
| A CCNP with `toPorts` deny ranges that end at 65535 crashes the node-local Envoy in 1.19.4. **Never use the mypka port-range-deny pattern** | inc-2026-10-05-002 |
| The manifests exist **unpushed** on `feat/lab-vlan-a` (worktree `../vdhinfra-lab`): 351296f (Cilium `vlanBypass [60]`, maxUnavailable 1) and c01afb0 (Multus thin, K1-K5 VAPs/RBAC, `lab-passkey` boundary, NAD **type vlan**, lab-probe, Flux-independent rollback pods) | git log, chg-009/010 planned |

## 2. Decision: path (a)

| Option | Verdict |
|---|---|
| Rev-1 A: Multus + `vlan` plugin inside the pod | **Dead.** It is dropped by the Cilium VLAN filter (section 1) |
| `vlanBypass [0]` (allow every VID) | Refused (Argus K6). It would also let a VID 10/200/250 frame through |
| **(a) Talos `enp89s0.60` with no address on node02+node03, then Cilium `vlanBypass [60]`, then Multus `macvlan` (bridge) on enp89s0.60** | **CHOSEN** |
| Cilium egress gateway / hostNetwork on a VLAN with an IP | Rejected. It would give the node L3 on LAB |
| D: in-cluster isolation only | Not LAB isolation. Fallback only |

The **order is mandatory: Talos link → Cilium roll → Multus.** The filter macro reads host links when the agent starts. It is keyed on the parent ifindex plus the VID, so it survives a later re-creation of enp89s0.60 as long as enp89s0 is not re-created. On a reboot, Talos networkd creates the link before kubelet starts Cilium.

### 2.1 Node exposure: what the node does and does not get on VLAN 60

1. **No IPv4 address and no route.** The VLANConfig has no `addresses` or `routes`, and no `DHCPv4Config`/`DHCPv6Config` document exists for the link. In multi-doc Talos, DHCP only runs for a link that has such a document. Proven by V1.
2. **No IPv6 link-local.** The kernel would auto-assign an `fe80::` address. Two things would follow. The node's own MAC would emit NDP/MLD frames tagged 60, which can flip node02's UniFi client record to LAB. LAB hosts could also reach `[::]`-bound host listeners over link-local with **no UDM in the path**. Countermeasure: per-node sysctl `net.ipv6.conf.enp89s0/60.disable_ipv6: "1"`, which removes the address even if it is applied after the link comes up. **Whether the sysctl lands after a reboot is UNVERIFIED** (KernelParam vs link-creation ordering), so it is risk R2.
3. **Cilium does not adopt the link.** With no address and no global route, auto-detection rejects it on two independent grounds, so no BPF program is attached, it is not masqueraded, and NodePort ignores it. `devices` stays auto. Pinning it in the same roll would add a node-down failure mode if a name were wrong, for no gain. **Defence in depth:** set `l2-policy.spec.interfaces: ["^enp89s0$", "^enp2s0$"]` so no future address on enp89s0.60 could make Cilium answer ARP for LB IPs on LAB. That is a CRD edit with no agent roll, in the same commit as `vlanBypass`. **Rule: enp89s0.60 never gets an address.**
4. **macvlan semantics.** In bridge mode a child cannot exchange frames with its lower device. The host also has no IP there, so pod→own-node traffic exits through the LAB default route to the UDM, where Lab→Internal BLOCK applies. Children on the same parent switch frames directly inside the kernel, and cross-node frames are switched at L2 inside VLAN 60. **Intra-LAB traffic (pod↔pod, pod↔DHCP lab client) is policed by neither Cilium nor the UDM.** LAB is one trust zone, so this is accepted.
5. **What UniFi sees.** Each lab pod appears as a wired client with a locally-administered MAC `02:16:06:00:00:xx` (tuning plugin, last octet = IP) on LAB-VLAN, uplinked via VDHPOESW01 port 18 (node02) or 16 (node03). The node MACs (`88:ae:dd:62:29:bf`, `88:ae:dd:62:17:a6`) stay on CLIENT-VLAN only. No switch write is needed. Client count goes up by one per lab pod.
6. **Apply is live, not a reboot.** In 1.12, network documents are reconciled by networkd without a reboot. `--mode=try` refuses changes that need a reboot, so it proves this. **Blip risk: low but UNVERIFIED.** Creating a VLAN adds a VID to the igc NIC filter, and no carrier change is expected. The parent `LinkConfig` (MTU and address) is unchanged. The test is a 1 s probe loop plus `dmesg` (V2). Do not drain: moving z2m and postgres is riskier than a sub-second blip.

## 3. UniFi (as built, chg-008, with Argus C1-C5)

Lab→External: ALLOW tcp 443, tcp 80, icmp, then BLOCK all. Lab→Gateway: ALLOW 53, 67, 123, icmp, then BLOCK all. Internal→Lab and Vpn→Lab: ALLOW tcp 443 + icmp **only to 172.16.6.9-.11**, plus respond. Every other zone pair is auto-BLOCK. The rollback ids are in chg-008 `validated`. The `passkey-lab.<domain>` A record is **deferred to A4**: Q3 must be settled first, then a manual static-dns A (never AAAA, never a DNSEndpoint), and DoH must still return NXDOMAIN afterwards.

## 4. Cluster isolation: delta to c01afb0

Keep K1-K5 as built: `--namespace-isolation=true` with global namespaces `kube-system` only; VAPs `lab-vlan-multus-pods` / `lab-vlan-nads`; no tenant `k8s.cni.cncf.io` RBAC; PSA restricted with no exemption; automount false; plain default-deny CNP + CCNP **with no deny rules and no port ranges** (inc-002); no-exposure VAP; services quota 0; digest-pinned multus/curl/netshoot; plugins v1.9.1 tarball sha256 fail-closed. The required changes are:

- **NAD** `lab-vlan60` becomes `{"type":"macvlan","master":"enp89s0.60","mode":"bridge","mtu":1500,"ipam":{static, unchanged}}` + `{"type":"tuning","mac":"02:16:06:00:00:09"}`. Keep the 0/1 + 128/1 routes.
- **VAP `lab-vlan-nads` regex** must byte-match `type macvlan`, `master enp89s0.60` (never bare `enp89s0`, which would put a pod on untagged CLIENT-VLAN), and `mode bridge`. Its message text changes to match.
- **Plugin install:** `macvlan static tuning` only. Remove `vlan`.
- **DS + lab pods:** label `vdhinfra.io/lab-vlan=true` is applied **only after V1 passes on that node**. The macvlan ADD fails if enp89s0.60 does not exist.
- **Gap for A4:** the NAD hard-codes one static IP and the VAP only admits the name `lab-vlan60`. Passkey web (.10) and api (.11) need two NADs. The VAP name check must widen to `lab-vlan60(-web|-api)?` and get the same regex with the IP pinned per name. The one-pod-per-node limit from rev 1 is gone.

## 5. Passkey Point on LAB

This is unchanged from rev 1 apart from the item below: LAB IP 172.16.6.10:443 with its own DNS-01 cert, no envoy, and web→api over LAB L2 to .11 (app knob UNVERIFIED). **A4 still depends on blockers B1-B3:** **B1** vendor image + digest, **B2** 1Password item `passkey-point-lab`, **B3** Entra hostname / redirect URI (= Q3, which also gates the A record). Without all three, day 2 stops after A3 (probe proven).

## 6. Runbook: two weekday mornings, never 17:00-22:00 (or 23:00-07:00)

Start at 09:30, after the household morning routine. Every k8s step deploys only via a fast-forward push to `main` after `git fetch` (memory `flux-deploys-from-main`). Run `ops freeze status` before each step. All high steps need a Themis pass with evidence review and an Argus verdict that exists **before** dispatch. Talos is applied with a talosctl matching the nodes (1.12.x; the local client is 1.13.5).

| # | Step | Window | Owner | Tier | Rollback (does not depend on Flux) |
|---|---|---|---|---|---|
| **Day 1** | | | | | |
| D1-0 | Gate: Themis + Argus on this rev, the Talos patch, and 351296f amended (`l2-policy.interfaces`). Locks `talos.node02/03` (add to CMDB), `k8s.cni.cilium`. Save the pre-change `talosctl get mc -o yaml` per node **off-repo** (it contains secrets) | 09:30-10:00 | Themis, Argus, Heph | - | - |
| D1-1 | **node02** Talos: per-node patch `lab-vlan60.yaml` (VLANConfig `enp89s0.60`, vlanID 60, parent `ethSel0`) + sysctl. Run `apply-config --dry-run`, then `--mode=try --timeout 3m`, then V1/V2/V3. The 3 min revert is itself the **removal rehearsal**: watch the link disappear. Then apply again with `--mode=no-reboot` to persist, and repeat V1-V3 | 10:00-10:40 | Heph | high | Within try: automatic revert. After persist: `talosctl apply-config --mode=no-reboot -f <saved pre-change>` (or a `$patch: delete` for the VLANConfig, UNVERIFIED), then `get links` shows no enp89s0.60, then revert talconfig in Git. Unreachable node: the try timeout reverts it by itself, which is why persisting only follows V1-V3 |
| D1-2 | **node03**: same as D1-1. Skip if D1-1 showed any blip | 10:40-11:20 | Heph | high | same |
| D1-3 | **Cilium** chg-010: `vlanBypass [60]`, maxUnavailable 1, `l2-policy.interfaces`. Roll all 6 agents one at a time. **Go/no-go 11:30** | 11:30-12:30 | Heph | high | `git revert` + push. Break-glass: `flux suspend hr cilium`, remove `vlan-bpf-bypass` from cilium-config, `rollout restart ds/cilium`. Effect: LAB goes dark, home unaffected |
| - | Day 1 ends with an idle link, the filter open for VID 60 only, and no CNI change. Overnight soak: re-run V1/V3 at 08:30 on day 2 | | | | |
| **Day 2** | | | | | |
| D2-0 | Gate: Themis + Argus re-review of c01afb0 amended to macvlan (section 4) by SHA. Locks `k8s.cni.multus`, `k8s.ns.lab-passkey` | 09:30-10:00 | Themis, Argus | - | - |
| D2-1 | Push Multus (CRD, RBAC, VAPs, DS with 0 pods). Label node02, canary, removal rehearsal R (`talosctl ls /etc/cni/net.d` = only 05-cilium.conflist), relabel. Then node03. **Go/no-go 10:30** | 10:00-11:15 | Heph | high | Heph's chg-009 Flux-independent list: `flux suspend ks`, unlabel, `rollback/cleanup-node0X.yaml` (hostNetwork, conf before binary), delete ns/DS/VAPs/CCNP, CRD last |
| D2-2 | `lab-passkey` boundary + NAD + lab-probe (172.16.6.9, node03), then the section 7 E2E | 11:15-12:30 | Heph + Hermod (hit counters) | high | `flux suspend ks lab-passkey-*`; `kubectl delete ns lab-passkey` |
| D2-3 | A record (Hermod, **medium**) + Passkey web/api (Heph, high): **only if B1-B3 are clear** | 12:30-15:00 | Hermod, Heph | medium / high | Delete the A record by id; revert the commit; delete the NADs |
| D2-4 | A5: Sander signs in with FIDO2 on Wi-Fi and on WireGuard. Atlas waits | his time | Sander | - | - |

**Full rollback order:** lab pods/ns → Multus (cleanup) → Cilium `vlanBypass []` → Talos link removal (node03, then node02) → UniFi in chg-008 reverse order. Each layer is harmless on its own once the layer above it is gone.

## 7. Validation plan (evidence into `ops/evidence/<chg>/`)

**Day 1, per Talos node (D1-1/2):**
- V1 `talosctl get links` shows enp89s0.60, type vlan, parent enp89s0, up. `get addresses` has **no row** for enp89s0.60 (v4 or v6). `get routes` has none via it. `get dhcp4/6` operators have none for it. `read /proc/sys/net/ipv6/conf/enp89s0.60/disable_ipv6` = 1.
- V2 1 s loop from the Mac: `nc -z` 172.16.2.82:50000 and :10250, plus control 1.1.1.1:443 and 172.16.2.81:50000, with timestamps. `talosctl dmesg` shows no igc link down/up. Ceph HEALTH_OK with all OSDs up. Family checks: HA `/api/` 200, FKB deviceInfo keuken, z2m bridge `online`, postgres16 cluster healthy, family-ai restartCount unchanged.
- V3 node silent on LAB: `talosctl pcap -i enp89s0 --bpf-filter 'vlan 60 and ether src <node MAC>' --duration 120s` captures **0 frames**, and UniFi `stat/sta` still shows the node MAC on CLIENT-VLAN.

**Day 1, Cilium (D1-3):** Heph's T-C1..C5 (devices unchanged, a probe loop during the roll, every L2 lease keeps a holder, family checks). In addition, `node_config.h` VLAN_FILTER on node02/03 is a `switch` that admits 60, and on node01/CPs it is still `return false`. `cilium-dbg statedb devices` lists enp89s0.60 as **not selected**. `l2-policy` interfaces read back.

**Day 2 (D2-1/2), Themis T2 negatives and the rest:**
- N1-N3 VAP negatives, plus the new ones: a NAD with `master enp89s0`, `type vlan`, or `mode vepa` is **Forbidden**, and so is a mypka pod carrying the annotation.
- T1 from lab-probe: Entra openid-configuration returns 200 and graph returns 401.
- **T2 (`nc -z -w3`, MUST FAIL):** 172.16.2.81/.82/.83:10250 and :50000 (**including node03, the probe's own host**, which proves macvlan cannot short-cut to the host), 172.16.2.84:50000, 172.16.2.240:6443, HA LB :8123, 172.16.2.1:443/22, 172.16.6.1:443/22, 172.16.4.1:443/22, 172.16.2.244:1883, 172.16.2.246:445, 172.16.4.20:80, 172.16.10.1:443, 192.168.12.1:443, 192.168.4.1:443, the UDM WAN IP:443, the MacBook IP, and tcp 22 to a public host. **MUST SUCCEED in the same run:** 1.1.1.1:443 (control) and `dig @172.16.6.1`.
- T3: 10.43.0.1:443 and 10.43.0.10:53 fail.
- T4 both ends: pcap on node03 `vlan 60` shows src 172.16.6.9 / MAC 02:16:06:00:00:09, and V3 (node MAC, 0 frames) is re-run. `stat/sta` lists the LAA MAC on LAB-VLAN and the node MAC on CLIENT-VLAN. The Lab→Internal and Lab→Gateway BLOCK hit counters rise during T2. `cilium-dbg monitor -t drop` shows **no DROP_VLAN_FILTERED** during T1. Hubble shows no lab-probe flow on eth0.
- T5: from the Mac on CLIENT-VLAN, `curl -k https://172.16.6.9/` returns the s_server page.
- **T5b (handed to Sander, change stays open):** off home Wi-Fi (phone hotspot), connect WireGuard. Check that AllowedIPs contains 172.16.6.0/24 or 0.0.0.0/0. Run `curl -k https://172.16.6.9/`, paste the output, and report back.
- T6 no collateral: day-1 family checks, plus cilium-envoy `assert failure` = 0 on node02/03.

## 8. Teardown

Use the section 6 rollback order. The per-lab parts are unchanged: install.yaml, A record, 1P item, Entra apps. Talos removal is a rolling `--mode=no-reboot` apply, node by node, with V1 showing the link gone. The **Passkey Point teardown is on Thu 2026-10-29 10:00**.

## 9. Open questions and risks

- **Q1/Q2** were settled as team decisions under Argus C1/C3 (443/80 egress, direct LAB IP). **Q3** is the hostname / Entra redirect URI (= B3). **Q4** is WireGuard AllowedIPs (T5b answers it).
- **R1** Link blip on the VLANConfig apply (igc) is UNVERIFIED. `--mode=try` and V2 bound it.
- **R2** The IPv6 sysctl has not been proven to persist across a reboot. Heph adds V1 + V3 to the Talos upgrade / reboot checklist for node02/03. Until then this is an untested path.
- **R3** The Cilium roll touches all 6 nodes, including node01 and the CPs (L2 lease failover of a few seconds per node).
- **R4** Intra-LAB traffic is unpoliced (section 2.1 item 4).
- **R5** If the `enp89s0` link is ever re-created, the filter macro goes stale until the agent restarts.
- **R6** Argus K4 asked for CCNP entity denies. The build has no deny rules because of inc-002. Argus must confirm in D2-0.

## 10. Side finding for Argus (not in scope)

The custom-zone auto-matrix gives IoT→Gateway ALLOW all. Lab already has its own Gateway BLOCK.
