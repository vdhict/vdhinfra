# Host firewall for the cluster nodes (S6): Talos ingress firewall first, Cilium host firewall rejected for now

- Status: proposed (2026-12-20), paper and read-only measurement only. Card tsk-2026-12-20-506, parent tsk-2026-10-05-017.
  Author: Heph. Reader: Argus (one review, GL-025). Closes accepted risk ar-026 (`ops/accepted_risks.yaml`) when built or rejected.
- Parent design: `docs/design/cluster-segmentation-20261220.md` section 9. Label: **measured** = read live on 2026-12-20
  (kubectl, `talosctl` read-only commands, no write); **derived** = reasoned from measured facts; **docs** = vendor documentation;
  **UNVERIFIED** = must be proven on the test cluster before use.

## 1. Question and answer

Node level is the uncovered layer: hostNetwork pods cannot be selected by a CiliumNetworkPolicy and bypass IPsec. Which vendor-built
control closes it (AGR-026)?

| Option | Verdict | Why |
|---|---|---|
| A. Talos ingress firewall (`NetworkDefaultActionConfig` plus `NetworkRuleConfig`, nftables `inet talos` / `ingress`, hook input) | **First candidate, gated by one test (ESP, section 5)** | Vendor way for Talos, config-only, applied without reboot, has `--mode=try` auto-revert, no dependency on the CNI agent being healthy |
| B. Cilium host firewall (`enable-host-firewall`, CiliumClusterwideNetworkPolicy with `nodeSelector`) | **Rejected for now** | Cilium docs list Host Policies as not supported with IPsec (docs 1.20 / 1.21-dev, issue 41854); this cluster runs `enable-ipsec=true` (measured). The Talos docs also warn a Cilium host firewall "may take precedence in the nftables chain and bypass OS level rules". Lockout recovery depends on the agent reaching the API server. Dropping IPsec to enable it is a fundamental change (named stop 6). Re-open if IPsec leaves the design. The 1.19.8 doc text itself is UNVERIFIED: only newer pages were readable |
| C. Do nothing | Stays as ar-026 until A is proven or rejected | |

What A buys, honestly (derived): the nodes sit in the client VLAN 172.16.2.0/23 with household devices (measured, section 7 of the
parent). Today any device there can reach etcd 2379/2380, kubelet 10250, apid 50000, trustd 50001, the Ceph daemons and every exporter.
After A only the six nodes, the pod network, the Mini and a short list of admin and household sources can. It does not stop an
attacker who already runs inside those sources.

## 2. Measured baseline (2026-12-20)

| Fact | Measurement |
|---|---|
| Nodes | master01 .84, master02 .85, master03 .86, node01 .81, node02 .82, node03 .83; Talos 1.12.12 on master01-03 and node02, **1.12.6 on node01 and node03** (F3.0 night 22-12 still to come) |
| Firewall today | `talosctl get nftableschain` returns no chain on node03: no ingress firewall, default accept |
| hostNetwork pods | 55: home-automation 3 (home-assistant on node03; esphome and music-assistant on node01), kube-system 22 (6 cilium, 1 operator, 6 fq-flow-limit, 3 each apiserver, controller-manager, scheduler), observability 6 (node-exporter on every node), rook-ceph 24 |
| Cilium | v1.19.8, `enable-ipsec=true` (10 keys, XfrmInError=1 baseline), `routing-mode=native`, `ipv4-native-routing-cidr=10.42.0.0/16`, kube-proxy replacement on, `enable-host-firewall=false` |
| Machine config | patches in `kubernetes/main/talos/patches/{global,controller,node}`; no `NetworkRuleConfig` or `NetworkDefaultActionConfig` anywhere in the repo; existing extra documents HostnameConfig, LinkAliasConfig, Layer2VIPConfig, LinkConfig |
| LoadBalancer IPs with hostNetwork backends | home-assistant 172.16.2.237:8123, music-assistant 172.16.2.238:8095 (L2 announced; after Cilium DNAT the packet is delivered locally, so it passes the host input chain, derived) |

### 2.1 Listening sockets per role (measured, `talosctl netstat -l -t -u -p` on all six nodes; loopback-only sockets left out)

| Role | TCP | UDP |
|---|---|---|
| Control plane (3 nodes) | 6443 apiserver, 2379 and 2380 etcd (2381 metrics), 50000 apid, 50001 trustd, 10250 kubelet, 10257, 10259, 10256 | none beyond below |
| All nodes | 10250 kubelet, 10256 and 4240 and 4244 and 9962 and 9965 and 30430 (healthCheckNodePort of service media/qbittorrent-bittorrent, LoadBalancer with externalTrafficPolicy Local; identified by Argus 20-12), 9100 node-exporter, 50000 apid, 7445 (init, local only in practice) | 5353 only where an app binds it |
| Operator node | 9234, 9891, 9963 cilium-operator | |
| Ceph (3 workers) | 3300 mon (msgr2), 6800-6805 osd/mgr/mds (Ceph default range is 6800-7568), 7000 mgr dashboard, 9283 mgr metrics, 9926 exporter | |
| node03: home-assistant and go2rtc | 8123 HA, 1400 (Sonos callback), 6054, 18554 and 18555 go2rtc | 1900 SSDP, 5353 mDNS, about 235 ephemeral UDP sockets in 32768-60999 (go2rtc and HA) |
| node01: esphome and music-assistant | 6052 and 6055 esphome dashboard/API, 8095 and 8097 and 8927 mass, plus an ephemeral mass port | 5353 mDNS (esphome, mass) |

### 2.2 Who connects (measured, conntrack on each node, flows whose destination is the node IP, aggregated by source group; raw flows not kept)

| Destination port | Seen from |
|---|---|
| 6443 (control plane) | node subnet (172.16.2.0/24, includes the Mini and the nodes) and the pod network |
| 2379 and 2380 and 2381, 10257, 10259 | nodes (2380) and pod network (metrics scrapes) |
| 50000 apid | one source per node in 172.16.2.0/24 (expected: the Mini, 172.16.2.201 and 172.16.3.200 are its addresses, measured) |
| 10250 kubelet | pod network (metrics) and nodes |
| 9100, 9962, 9963, 9965, 9283, 9926, 4244 | pod network (Prometheus) and 172.16.2.0/24 |
| 3300, 6800-6805 Ceph | nodes (172.16.2.0/24) and the pod network (operator, CSI, clients) |
| 4240 cilium health | nodes |
| 8123 HA | pod network only (the Envoy gateway), 71 flows on node03; no direct LAN client in this snapshot |
| 6052 esphome, 8095 mass | 172.16.2.0/24 |
| ICMP | 172.16.2.0/24 |
| Explained (Argus 20-12) | outbound flow from every node to discovery.talos.dev (18.226.100.232:443, machineconfig serviceEndpoint); egress allow, return traffic is established; no inbound exposure |

Not seen in this snapshot but known needed: mDNS and SSDP replies, Sonos callbacks on 1400, IoT devices reaching HA. A snapshot is not an
audit; section 6 R2 repeats it for seven days.

## 3. Rule design (Talos)

Allow-only model: a `NetworkRuleConfig` is a list of allowed source subnets per port selector; there is no deny rule and no logging in
the documented schema (docs). Default action `block` plus rules. Protocols selectable: tcp, udp, icmp, icmpv6 (docs, v1.14 reference).
Built in for `block`: loopback, siderolink, kubespan always accepted; ICMP rate limited; pod-to-service traffic on native-routing CNIs
accepted; established and related connections accepted (derived from the documented chain). Egress is never touched.

Sources (named groups, each one a `NetworkRuleConfig` ingress entry):

- NODES: the six node addresses as /32 entries.
- PODS: 10.42.0.0/16 (Prometheus, Rook operator, CSI, Envoy to HA, apiserver webhooks: measured as real callers above).
- ADMIN: Mini 172.16.2.201/32 and 172.16.3.200/32; the Headscale/WireGuard admin path is UNVERIFIED: measure the source the nodes
  see for a `talosctl` call over remote access before R3 and add exactly that.
- HOUSE: 172.16.2.0/23 (CLIENT), 172.16.10.0/23 (SERVER), 172.16.4.0/23 (IOT) from the UDM VLAN list. GUEST, LAB and PRINTER excluded.

Rules per role (control-plane patch and worker patch, both under `patches/`, plus the global default action last):

| Role | Port | Protocol | Sources |
|---|---|---|---|
| all | 50000 apid | tcp | NODES, ADMIN |
| all | 10250 kubelet | tcp | NODES, PODS |
| all | 4240, 4244, 10256 cilium | tcp | NODES, PODS |
| all | 9100, 9962-9965, 9234, 9891 | tcp | NODES, PODS |
| all | 30430 | tcp | LAN (health check qbittorrent LoadBalancer) |
| control plane | 6443 | tcp | NODES, PODS, ADMIN, HOUSE (kubectl from laptops; narrow to ADMIN after R3 if the audit shows no HOUSE caller) |
| control plane | 50001 trustd | tcp | NODES |
| control plane | 2379-2380 etcd | tcp | control-plane /32s only |
| control plane | 2381, 10257, 10259 | tcp | NODES, PODS |
| worker | 3300, 6800-7568 Ceph | tcp | NODES, PODS |
| worker | 7000, 9283, 9926 | tcp | NODES, PODS |
| worker | 8123 HA, 8095 and 8097 and 8927 mass, 1400 Sonos, 6052 and 6054 and 6055 esphome, 18554 and 18555 go2rtc | tcp | HOUSE, PODS |
| worker | 5353 mDNS, 1900 SSDP | udp | HOUSE |
| worker | 32768-60999 (SSDP unicast replies, go2rtc media) | udp | HOUSE, only after audit proves it is needed |

Why role patches and not per-node: HA, ESPHome and music-assistant are not pinned to a node (measured: no nodeSelector or affinity in their
manifests, only `hostNetwork: true`). They can move to any worker, so every worker carries the same app rules; control planes carry none
of them. If R2 shows the wide UDP range is needed, pin the three apps with a label and restrict that rule to the labelled workers in the
same change.

## 4. mDNS and SSDP (HA, ESPHome, music-assistant)

- mDNS: queries go to 224.0.0.251:5353 and answers come back to port 5353, so `udp/5353` from HOUSE covers both. The IoT VLAN 250 reaches
  the apps today only if the UDM reflects mDNS between VLANs; the reflector setting is UNVERIFIED and is read in R2 from the UDM
  (read-only API) before a rule is chosen for 172.16.4.0/23.
- SSDP: the search goes out to 239.255.255.250:1900, but a device answers unicast to HA's random source port, which no conntrack entry
  matches. That is the case a default block breaks silently (discovery works from cache for days, then new devices vanish). It is why the
  UDP ephemeral range is in the table as a conditional rule, and why the audit must include a deliberate discovery action (add-device flow
  in HA, ESPHome adopt, mass player scan) while the firewall is in try mode.
- Multicast reaches the input chain like any packet: the rules above apply by destination port, not by multicast group.
- Established flows (HA to ESPHome devices on 6053, HA to Sonos, mass to players) are outbound-initiated and accepted by conntrack.

## 5. The ESP gate (decides the whole design)

Cilium IPsec carries node-to-node pod traffic as ESP (IP protocol 50). `NetworkRuleConfig` cannot name protocol 50 and the docs do not
list ESP as accepted. In `block` mode the first ESP packet of a security association is a new, untracked flow at the input hook and
would be dropped (derived, UNVERIFIED). If so, cross-node pod traffic dies the moment the firewall turns to block.

Gate G0, on the test cluster (`just test up`, IPsec on, same Talos and Cilium versions as production):

1. Apply the full rule set with default `block` to one test node in try mode.
2. Read: `cilium-dbg encrypt status` (XfrmInError and counters), `ip xfrm` counters via `talosctl read /proc/net/xfrm_stat`, a pod-to-pod
   test across that node, `talosctl get nftableschain -o yaml`.
3. Pass = cross-node pod traffic works and XfrmInError does not rise over a 10 minute test. Fail = Talos ingress firewall cannot run
   in block mode beside IPsec; stop, record in ar-026, and choose between (a) staying on ar-026 with source-side hardening (bind the
   exporters to the node address, keep 30430 for the qbittorrent health check), (b) replacing IPsec, a fundamental change (named stop 6, Sander), (c) a UDM
   firewall rule for traffic into the client VLAN from other VLANs only (does not help inside the VLAN).

## 6. Staged rollout (canary, rollback, read-back; AGR-082, GL-025)

Nothing below starts inside the Talos F3 windows (no cluster changes after 00:30 tonight, none 01:00 to 08:00 on 21-12 and 22-12; F3.0 day
21-12 10:00-14:00 and F3.0 night 22-12 01:00-04:00, then F3.1 on 04-05 Jan and F3.2 on 07-08 Jan). Ops lock `cluster-track-f` must be free
and one change line per step (`./ops/ops change new`).

| Step | What | Gate to next | Rollback |
|---|---|---|---|
| R0 | This design, Argus review (one) | review accepted | n/a |
| R1 = G0 | Test cluster ESP test (section 5), plus the discovery test with a stub mDNS/SSDP responder | G0 pass, both | delete the test config |
| R2 | Audit, read only, 7 days: conntrack baseline script `hack/ops/tsk-2026-12-20-506-ingress-baseline.sh` run morning and evening on all six nodes (prints aggregates only, raw flows deleted), UDM mDNS setting read, the 18.226.100.0/24 flow explained, ADMIN source over remote access measured, 30430 identified | rule table in section 3 amended from the data, Argus does not need a second review unless a source widens | n/a |
| R3a | Rules with default **accept** (no effect, proves the documents parse) on all six nodes through git and `just main talos apply-node`, one node per run | `talosctl get nftableschain` shows the chain on every node, health checks green | revert commit, apply-node |
| R3b canary | Default **block** on **node02** only (no HA, ESPHome or mass there; Ceph runs there), applied with `talosctl apply-config --mode=try --timeout 10m` from the Mini, nothing confirmed by hand means automatic revert | in the 10 minutes: Ceph HEALTH_OK, `kubectl get nodes` Ready, Prometheus targets for node02 up, `cilium-dbg encrypt status` XfrmInError unchanged, `talosctl -n .82 version` from the Mini. Then confirm (persist) and watch 24 h | the try timeout; after confirm: revert the commit and `just main talos apply-node node02` (no reboot) |
| R3c | node01 and node03 (the app workers), one per day, with a discovery action (HA add-device scan, ESPHome adopt, mass player scan) inside the try window; HA 200 and one Sonos event are the read-back | same checks plus HA entity states not unavailable for more than 2 minutes | as R3b |
| R3d | Control planes: master03 first, then master01, then master02 (never the etcd leader first; read it with `talosctl etcd status`), one per night, etcd member count 3 and `kubectl get --raw=/readyz` between nodes | etcd healthy 3/3 after each | as R3b; losing one of three tolerated, never two |
| R4 | `ar-026` closed in `ops/accepted_risks.yaml` with the measured read-back, topology and cmdb updated | | |

Rules of the road: rules and default action are separate commits (rules first); the try window is the only enforcement test; the Mini's
address is in ADMIN before any block; apply order inside a role is workers before control planes. Out-of-band route if apid is lost: the
PiKVM runbook (`docs/runbooks/pikvm-letsencrypt-cert`) names a PiKVM, but which node it serves is UNVERIFIED and must be measured
before R3b; without it the only recovery for a blocked apid is the try-mode timeout, so no block is ever applied outside try mode on a
node whose console is not reachable.

## 7. Talos upgrade interplay

- The firewall documents are part of the machine config, persist across `talosctl upgrade` and are re-rendered by `talhelper genconfig`;
  add them to `talconfig.yaml` patches so every genconfig for 1.12.12, 1.13.13, 1.14.8 carries them.
- Never roll out between F3 steps of the same node group, and not while versions differ in a way that matters: today node01 and node03 are
  on 1.12.6, the rest on 1.12.12. `NetworkRuleConfig` exists since Talos 1.7, so both run it, but the first enforcement canary is node02
  (already on 1.12.12).
- The Talos upgrade needs apid 50000 and, per node, trustd 50001 from the Mini: both are in ADMIN/NODES. The upgrade drains and reboots a
  node; the firewall comes up with the machine config at boot, before kubelet, so the node is protected during start and pods only matter
  once Cilium is up (derived). Add to the F3 post-check: `talosctl get nftableschain` shows the chain and the node still answers `talosctl
  version` from the Mini.
- Re-run G0 on the test cluster for every Talos minor (1.13, 1.14) before F3.1 and F3.2 touch production; a changed default chain would break
  the ESP result silently. The docs differ between 1.12 and 1.14 only in wording as read today (derived); the reference lists the same fields.
- A Cilium upgrade (Cilium 1.21 per F4b) re-checks nothing here, since Option A does not depend on the CNI, which is a reason to prefer it.

## 8. Checklist for Argus

1. Is the rejection of Cilium host firewall (IPsec unsupported) enough, or should the 1.19.8 docs be read first? (UNVERIFIED for 1.19.)
2. Is gate G0 (ESP) a hard stop, and are the three fallbacks in section 5 complete?
3. Are the sources HOUSE and PODS too wide for control-plane 6443 and the app ports, given the nodes share the VLAN with household devices?
4. Is node02 a fair first canary, and is the try-mode timeout enough as the rollback when no console route is proven?
5. Is the conditional UDP range acceptable if the audit proves it, or should the apps be pinned first?

## 9. Argus review (2026-12-21, tsk-2026-12-20-506): first verdict NO-GO for default `block` beside IPsec, superseded by 9.3 (GO with conditions)

Labels: **measured** 2026-12-21 00:07 on the Mini (read-only talosctl and kubectl), **source** = Talos v1.12.12 `nftables_chain_config.go` (identical in v1.12.6; v1.13.0 differs only in `pointer.To` versus `new`).

Findings:

1. **ESP does not survive `block` (source, measured).** The ingress chain in block mode accepts only: `lo`, `siderolink`, `kubespan` interfaces; conntrack established and related; ICMP (rate limited); pod/service CIDR to pod/service CIDR; host DNS; the configured rules; policy DROP. There is no rule for IP protocol 50 and `NetworkRuleConfig` can only name tcp, udp, icmp, icmpv6. Measured: node02 and node01 hold conntrack entries for icmp, tcp, udp and igmp only, none for protocol 50, while Cilium reports IPsec with 10 keys and live traffic. ESP is therefore untracked, so the established rule never matches it, and it falls to policy DROP at the input hook. The design's "derived, UNVERIFIED" becomes **likely failure**; G0 stays as the proof, not as an open question.
2. **KubeSpan and discovery are fine.** KubeSpan is not in the machine config (0 matches on node02) and its interface is trusted anyway; discovery is outbound to discovery.talos.dev:443, return traffic is established (Argus 20-12).
3. **R3a is not a no-op (source).** With default `accept` each rule still compiles to "drop sources not in the list for these ports" (inverted source match, verdict drop) in both the input and the prerouting chain. So R3a enforces on every listed port and needs try mode and the full source list exactly like R3b. The sentence "no effect, proves the documents parse" is wrong.
4. **The prerouting chain** (priority NATDest minus 10) additionally drops NEW tcp/udp to the node's own addresses outside the allowed ports. NodePort and LoadBalancer traffic that Cilium DNATs in BPF should not reach it as a node-address new flow, but that is **UNVERIFIED**: add one NodePort and one L2 LB IP check (qbittorrent 30430 path, HA 172.16.2.237:8123) to G0.
5. **Noisy baseline:** node02 shows `XfrmInStateProtoError` 4995 and `XfrmInError` 12 (node master01: `XfrmInNoStates` 2). "XfrmInError does not rise" is too weak as a pass test; compare the deltas of all `XfrmIn*` and the cilium `Errors` line over the window.

Verdict and conditions:

- **NO-GO (superseded by 9.3)** for default `block` on any production node while Cilium IPsec is on, unless G0 passes (it passed, see 9.2 and 9.3).
- **GO** for G0 (below) and for a fourth fallback that needs no ESP rule: **(d) default `accept` plus the port rules of section 3, in try mode first.** It denies the sensitive ports (apid 50000, trustd 50001, etcd, kubelet 10250, Ceph, exporters, 6443, the hostNetwork app ports) to everything outside the allowed sources and leaves ESP, ICMP and every unlisted port alone. Cost: a new hostNetwork port is open until it is added (add a check to the posture scan that every listening port on a node is either in the rule table or accepted). Same canary order, try mode, rule table and audit as section 6; no fundamental change, so no named stop.
- Section 8 answers: (1) Cilium host firewall stays rejected, no need to read 1.19 docs first; the Talos doc warning plus IPsec is enough. (2) Yes, G0 is a hard stop for `block`; fallbacks (a) to (c) plus (d) are complete, (d) is the recommended one. (3) 6443: narrow HOUSE to ADMIN plus the laptops' measured source after R2; app ports from HOUSE are acceptable only for the three ports that need it, drop the conditional 32768-60999 range unless the audit proves it and pin the three apps to labelled workers first (answers 5). (4) node02 is a fair canary (1.12.12, no hostNetwork app); try-mode timeout is enough only if `talosctl` from the Mini is the single control path and the Mini address is in ADMIN; the PiKVM node is still unmeasured, so never `block` outside try mode (already in section 6). (5) see (3).
- Conditions before R3a or R3b: R2 audit finished; change line per step; ops lock `cluster-track-f` free; nothing between 01:00 and 08:00 on 21-12 and 22-12 (F3 windows).

### 9.1 G0 test plan (test cluster), run status

Prerequisites measured 2026-12-21 00:10: no test cluster is running (no qemu-system process; the pid files in `kubernetes/test/qemu` date from May and the qcow2 disks are gone); Docker is not installed on the Mini; QEMU start needs `sudo` for vmnet and `sudo -n` asks for a password; the Mini has 16 GiB RAM against 22 GiB of planned VM memory; the test configs contain no IPsec setting, so IPsec must be added to the test Cilium values first. So G0 **was not run** (a vmnet-shared NAT test net is separate from production, but it cannot be started without Sander's sudo and would compete with the Mini's duties). Plan:

1. Cluster: 1 control plane and 2 workers (not 3: memory), Talos v1.12.12 (the test default says v1.12.6, set it to production's), Cilium v1.19.8 with the production values (`enable-ipsec=true`, native routing, kube-proxy replacement), same Talos kernel. Alternative without sudo and RAM: Talos in Docker on a Linux host with the xfrm and nf_conntrack modules; document that the kernel is the host's, so a pass there is weaker evidence than QEMU.
2. Baseline before any firewall: pod-to-pod `iperf3` or `curl` across two workers, `cilium-dbg encrypt status`, and `talosctl read /proc/net/xfrm_stat` on both; check there is no protocol 50 entry in `/proc/net/nf_conntrack` (same as production).
3. Apply the section 3 rules (test addresses) with default `block` to worker-1 only: `talosctl apply-config --mode=try --timeout 10m`.
4. Read, for 10 minutes: `talosctl get nftableschain -o yaml` (the counters of the policy and of the established rule), pod-to-pod traffic crossing worker-1 (ping, curl, a 100 MB transfer), the delta of every `XfrmIn*` line and of the cilium `Errors` line, `tcpdump -n proto 50` on worker-2 to see ESP leave and whether replies arrive.
5. Pass = transfer runs, no stall, all XfrmIn deltas 0, nft drop counter not rising on ESP. Expected: fail (ESP dropped, cross-node pod traffic on worker-1 dies); the try timeout reverts it.
6. Repeat with fallback (d): default `accept` plus the same rules, same checks, plus: from a non-allowed source the sensitive ports time out (`nc -vz`), from allowed ones they answer, ESP and ICMP pass, a NodePort and an L2 LB IP still answer.
7. Repeat per Talos minor (1.13, 1.14) before F3.1 and F3.2.
Evidence: `ops/evidence/<chg-id>/argus-hostfw-g0-<UTC>.txt`, fixed fields only.

### 9.2 G0 run (Heph, 2026-12-21): PASS in Docker, ESP is not dropped

Evidence: `ops/evidence/chg-2026-12-21-005/argus-hostfw-g0-20261220T2345Z.txt`. Measured on vdhnblin01 (Docker without sudo, Talos 1.12.12, Cilium 1.19.8 with IPsec, 1 control plane and 2 workers; torn down afterwards).

- Default `block` plus rules on one worker in try mode: 26 of 26 cross-node 100 MB transfers OK, every `XfrmIn*` delta 0, cilium Errors delta 0, xfrm byte counters kept rising. Auto-revert after the timer worked (chain gone).
- Cause (reading of the evidence, derived): Cilium native routing runs ESP between the `cilium_host` addresses, which sit in the pod CIDR. The block chain accepts pod/service CIDR to pod/service CIDR before the policy, so ESP is accepted by that rule and not by conntrack. Production matches: `ip xfrm state` on node02 shows src/dst 10.42.x.x (measured 2026-12-21).
- So finding 1 above ("ESP falls to policy DROP") is not reproduced; the NO-GO premise needs Argus's second look. Limits: host kernel, not the Talos kernel; QEMU run still advisable; repeat per Talos minor.
- Fallback (d) also tested (restricted sources time out from a non-allowed host, allowed source answers, transfers OK).
- Prepared, not applied: `hack/ops/tsk-2026-12-20-506-hostfw/` (rule documents per role, `hostfw-try.sh` with the xfrm delta check). It lives outside `kubernetes/main/talos/patches` so no `apply-node` or F3 upgrade picks it up. Refuses without `--r2-done`, a held `cluster-track-f` lock or inside the frozen windows.

### 9.3 Argus second look (2026-12-21 00:50 Amsterdam): finding 1 withdrawn, default `block` is GO with conditions

Labels: **measured** on all six production nodes 2026-12-20 23:45 UTC (read-only, `ip xfrm state` in each cilium-agent pod, kubectl `get nodes`), **source** Talos v1.12.12 `nftables_chain_config.go` lines 244-263 (re-read today), **derived** where said.

- **Measured:** every one of the six nodes holds exactly 10 xfrm states (5 peers, both directions); all 60 outer addresses are `10.42.x.x`, equal to the node's own `cilium_host` /32 and its peers' (`10.42.0.132`, `.1.174`, `.3.121`, `.2.87`, `.4.169`, `.5.50`). No outer address is a node LAN address (172.16.2.x). Pod CIDR is `10.42.0.0/16` (talconfig line 16, `--cluster-cidr`), each node holds a /24 of it.
- **Source:** in block mode the rule "allow Kubernetes pod/service traffic" matches source in pod plus service CIDRs and destination in the same set, with no protocol field, so it accepts every IP protocol including 50. It sits before the policy drop. This explains the G0 pass and makes finding 1 wrong: ESP is untracked by conntrack, but it never reaches the policy because this rule accepts it first. My conntrack inference ignored that the outer addresses are pod-CIDR addresses.
- **Verdict:** finding 1 withdrawn. NO-GO for default `block` becomes **GO with conditions**; fallback (d) stays the lower-risk first step and the fallback if a condition fails. Findings 2 to 5 stand.
- **Conditions for `block`:**
  1. Canary node02 in try mode only (as section 6); the real Talos-kernel proof is that canary, with `hostfw-try.sh` comparing all `XfrmIn*` and the cilium Errors line before and after. A QEMU repeat is not required: the chain is nftables rule logic, the same on host and Talos kernel; the host-kernel limit of G0 is covered by the canary, which reverts by itself.
  2. Invariant that must hold, re-measured before each node: all xfrm outer addresses are inside `10.42.0.0/16` (one `ip xfrm state` count per node). If Cilium ever uses LAN addresses (tunnel mode, a changed IPAM or pod CIDR, native routing change) the premise is gone and `block` is NO-GO again.
  3. R2 audit: **not finishable now** (it is a seven-day audit, section 6). Done: 18.226.100.0/24 explained (discovery.talos.dev, outbound), 30430 identified. Open: the seven-day conntrack baseline (script `hack/ops/tsk-2026-12-20-506-ingress-baseline.sh`, read-only, run morning and evening from 21-12), UDM mDNS setting, ADMIN source over remote access. Until it is done, only the rules for ports with no LAN consumer may be enforced; the app ports (HA 8123, ESPHome, Sonos and Music Assistant) stay open to HOUSE as in the table, and 6443 stays wide.
  4. Unchanged from the first review: ops lock `cluster-track-f` free, change line per step, nothing in the F3 windows (01:00 to 08:00 on 21-12 and 22-12), the Mini address in ADMIN, never `block` outside try mode, the NodePort and L2 LB IP check on the canary (finding 4: not covered by the G0 evidence, so still UNVERIFIED, check it on node02).
- **Not applied.** Possible user impact (HA, ESPHome, Sonos unreachable if a source is missing) goes to Sander first. Smallest question: "Mag het team op één worker (node02, zonder eigen apps) een firewall-proef draaien die na 10 minuten zichzelf terugzet, met kleine kans dat Home Assistant, ESPHome of Sonos een paar minuten niet bereikbaar zijn?"
