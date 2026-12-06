# Remote access plan A: WireGuard on UDP 443 (KPN WAN) to a cluster endpoint

- Status: **proposed**, 2026-10-20. Change: **chg-2026-10-19-002** (medium). Argus ruling due **Thu 2026-10-22**, build **Sun 2026-10-25**.
- Owners: platform (`k8s-engineer` for the cluster, `udm-engineer` for the UniFi forward), observability skill for the rules. Author: Daedalus. No production writes.
- Anything not proven live or in source is marked **UNVERIFIED** and gets a test in section 8.

## 1. Context (facts)

| Fact | Source |
|---|---|
| The hotel network drops outbound UDP 51820. In both toggle windows, not one packet reached the KPN WAN rule | `ops/evidence/chg-2026-10-19-002-wireguard-443/m1m3-poll-*` |
| UniFi 10.6.106 refuses its own WG server on 443 and 123 (`WireguardPortIsRestricted`) and on 4500 (`LocalPortRestrictedForL2tp`). Every attempt was rolled back. VDHNGFW is disabled with 0 peers. The WAN rule is udp 51820 only | `c3-fail-*`, `c3prime-*`, changes.jsonl `rolled_back` 21:22:56Z |
| Port forwards today: tcp 80 (all WANs, to the NAS), tcp_udp 61952 (Ziggo), tcp 32400 (all WANs). **Nothing on UDP 443.** External->Gateway is block-all except udp 51820 | `m6-wan-tcp80-*` |
| Envoy has **no UDP/443 (QUIC) listener**. An Alt-Svc clear patch exists precisely because of that | `network/envoy-gateway/gateway/altsvc-clear-policy.yaml` |
| Cilium 1.19.4: `kubeProxyReplacement`, `loadBalancer.mode: snat`, `bpf.masquerade`, `routingMode: native`, L2 announcements. A single `l2-pool` covers 172.16.2.0/23. `l2-policy` has no serviceSelector, so it matches every LB service on every node | `kube-system/cilium/app/*` |
| Cilium docs: L2 announcements are **incompatible with `externalTrafficPolicy: Local`** (the IP can be announced from a node without a backend, so traffic drops) | docs.cilium.io l2-announcements |
| DSR + L2 + hostNetwork failed in the 2026-04 migration. The cluster runs SNAT | memory `feedback_migration_lessons` |
| Talos v1.12.6 / k8s v1.35.3. `admissionControl` is deleted, so there is no PSA default. Only the 3 workers schedule pods, and each one carries family-critical pods. KubeSpan is off | `talos/talenv.yaml`, `patches/controller/cluster.yaml`, `docs/design/forgejo-runner.md` s1 |
| HA is `hostNetwork: true`, LB 172.16.2.237. envoy-internal LB is 172.16.2.241 | HA helmrelease:84, `cluster-settings.yaml` |
| Argus C7 minimum scope: DNS 172.16.2.1, tcp 443 to .241, tcp 8123 to .237, icmp. No Gateway mgmt, no Lab/Hotspot/Dmz, no peer-to-peer. A PSK per peer, one /32 per peer | `qa_passed` 21:05:50Z + 21:14:44Z |

**The key consequence:** a cluster endpoint must masquerade peer traffic to its pod IP (Cilium drops foreign source IPs from an endpoint). After that, Cilium SNATs the traffic to a node IP in CLIENT-VLAN. Destinations in 172.16.2.0/23 are on the same L2, so the **UDM never sees this traffic**. The 12 `WG443:` UniFi policies on 192.168.12.0/24 **cannot enforce plan A**. Enforcement moves into the cluster.

## 2. Options

**Where the endpoint runs**

| Option | For | Against | Hours |
|---|---|---|---|
| **E1 Pod (kernel WG, NET_ADMIN, own namespace)** | GitOps, Flux rollback, CNP enforcement, metrics, no hardware | Needs NET_ADMIN and `ip_forward` in the pod netns. Shares a worker with family pods | 7 |
| E2 Dedicated small node (e.g. a Pi) | Isolated blast radius | Hardware buy = money (owner). New OS outside GitOps. Not doable by Sunday | 10 + purchase |
| E3 The Mini | Already on 24/7 | uid 501 is shared with myPKA, and the host holds agent tokens. Internet-facing on the Atlas host. pf NAT is not in Git | 4, rejected on security |
| E4 Talos host WG via machine config | No pod | No NAT or forward filtering in Talos. The key sits in the machine config. A node change for a VPN | 6, rejected |

**How UDP 443 reaches it**

| Option | Source IP | Verdict |
|---|---|---|
| **I1 Dedicated LB IP, `eTP: Cluster`, pod pinned to node01, own L2 policy pinned to node01** | Preserved: the announcer is the backend node, so no SNAT hop (UNVERIFIED, proven by T3) | **Pick** |
| I2 `eTP: Cluster`, unpinned | SNAT to a node IP whenever the lease holder is not the pod's node. Ingress CNP can then no longer tell world from LAN | Reject |
| I3 `eTP: Local` | Unsupported with L2 announcements (Cilium docs) | Reject. Side finding: qbittorrent uses it today |
| I4 hostNetwork/hostPort | Puts wg0 and the routes in the node netns. The memory lesson applies | Reject |

## 3. Decision

E1 + I1. Namespace `remote-access`, app `wg443` (bjw-s app-template), 1 replica, `Recreate`, `nodeSelector` node01. node01 is chosen because it has no Lab-VLAN trunk (that is node02/03). Images are vendor-only and digest-pinned: `lscr.io/linuxserver/wireguard` (kernel WG via wg-quick) plus the sidecar `mindflavor/prometheus_wireguard_exporter` 3.6.6. Service `wg443`, type LoadBalancer, `lbipam.cilium.io/ips: 172.16.2.234` (proposed; must be proven free in V0), port 443/UDP -> 51820. The UDM forward is **wan2 (KPN) only, UDP only**: `<kpn-wan-ip>:443 -> 172.16.2.234:443`. The tunnel is **split**: peers route only the allowed /32s, and the hotel carries their internet traffic.

## 4. Reach (least privilege, three layers)

Tunnel subnet: **10.250.12.0/24** (proposed; server .1, Mudi .2, MacBook .3, iPhone .4, canary-incluster .250, canary-external .251). It does not overlap 10.42/16 or 10.43/16.

**Hotel LAN overlap (measured 2026-10-21):** a hotel Wi-Fi handed the MacBook an address in 172.16.0.0/16, which
contains our 172.16.2.0/23. On that network, Teleport needed a host route added by hand. The split tunnel's allowed
destinations are /32s, which win over the hotel's on-link /16 by longest-prefix match. Keep the AllowedIPs as /32s,
never /23 or /16, and add the route check to T-tests. A different home LAN range stays a later option, not part of
this change.

1. **Cryptokey routing.** Each peer has AllowedIPs = one /32 and its own PSK. A source address is bound to its key.
2. **In-pod nftables** (ConfigMap, applied at PostUp; FORWARD policy drop): per-peer source /32 allows to `172.16.2.1` udp/tcp 53, `172.16.2.241` tcp 443, `172.16.2.237` tcp 8123, icmp to those three, plus established traffic. Then masquerade on eth0. wg0->wg0 is dropped (no peer-to-peer). `canary-external` gets **no FORWARD rule**, only INPUT icmp to 10.250.12.1. The in-pod rules see LB IPs, before Cilium translates them.
3. **CiliumNetworkPolicy** on `wg443` (the outer ceiling; allow-only, with no deny rules and no port ranges, per inc-002):
   - egress `toCIDR 172.16.2.1/32` 53 udp/tcp + icmp;
   - egress `toEndpoints` envoy-internal pods (`gateway.envoyproxy.io/owning-gateway-name: envoy-internal`, ns `network`) on the container port (10443, to confirm);
   - egress `toEntities [host, remote-node]` tcp 8123. HA is hostNetwork, so this is the only selector. Cost: 8123 on every node IP; only HA listens there;
   - ingress udp 51820 `fromCIDRSet 0.0.0.0/0 except 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10`, plus `fromEndpoints` the canary pod, plus Prometheus to tcp 9586;
   - everything else (world, Lab, Hotspot, NAS, VIP, other pods) falls to default-deny.

**Into the endpoint from Lab, Hotspot and Dmz:** UniFi Lab->Internal is auto-BLOCK (CMDB `net.firewall.zone.lab`). Hotspot->Internal and Dmz->Internal are read back in V0. The CNP ingress `except` list is the second layer, and it also blocks a NAT-loopback path from those zones if their source survives. The pod gets **no Multus NAD**. The existing VAP `lab-vlan-nads` already confines NADs.

**UniFi's role** shrinks to the forward plus its auto-allow policy. The 12 `WG443:` policies stay inert until VDHNGFW is deleted (F5 change), then they go.

## 5. Keys

- The **server private key, peer public keys and PSKs** live in one 1Password item `wg443-server` in vault home-infra. It is in Connect scope on purpose. ExternalSecret `wg443` templates `wg0.conf` into Secret `wg443-config`. A secret change triggers a pod restart.
- **Peer private keys never reach the cluster.** Device-side keygen is preferred, so only the public key travels. Where the team generates a key, do it in a 0700 scratch dir with 0600 files, written via `--data @file` (Argus C8). The full peer config goes to the owner through a 1Password item **outside** Connect scope, or a 0600 file in `~/mypka-handoff`. Never through ntfy, chat, git, evidence or argv. Evidence records the first 8 characters of each public key plus sha256 equality, nothing more.
- The canary-incluster key sits in item `wg443-canary` (ExternalSecret in `remote-access`). The canary-external key is a GitHub Actions secret (Q2). Both peers have the scope above, so a leak of canary-external reaches only 10.250.12.1.
- **Revoke:** remove the peer from the item, let ESO refresh, and check that the pod restarts and that `wg show` no longer lists it (count only).

## 6. Plan

| Step | When | Owner | Rollback |
|---|---|---|---|
| V0 read-only checks (section 8) | Thu 22-10 | platform | none |
| **P0 create the UniFi forward `enabled=false`**, read back. A refusal surfaces before Sunday, not during the build | Thu/Fri, after Argus | udm-engineer | DELETE by id |
| B1 merge to **main**: namespace (PSA enforce privileged, warn restricted), CNP, ExternalSecrets, app, Service; `l2-policy` gets `serviceSelector NotIn app=wg443`; new `l2-wg443` (serviceSelector wg443, nodeSelector node01) | Sun 25-10 | k8s-engineer | `git revert` + Flux |
| B2 T1 in-cluster canary green, then enable the forward, then T2 + T3 | Sun | platform | forward off |
| B3 peers Mudi -> MacBook -> iPhone into the item, config handoff, T4 | Sun/Mon | platform + ops-build | remove peer |
| B4 CMDB `app.wg443` + note "udp/443 on wan2 taken", alert rules live, T5 drill | Sun | platform | revert |

`ip_forward`: the k8s 1.35 kubelet treats `net.ipv4.ip_forward` as unsafe. **Pick (Q4):** a privileged init container that only runs `sysctl -w net.ipv4.ip_forward=1` in the pod netns, while the main container gets `NET_ADMIN` only (drop ALL, no privileged). The alternative is Talos kubelet `allowedUnsafeSysctls`, which is a rolling worker change and too much for Sunday.

## 7. Rollback (automatic, AGR-099)

1. **The forward goes off first** (PUT `enabled=false`, read back). That closes the WAN.
2. **Then scale to 0** (`replicas: 0` commit to main; `kubectl scale` only as an emergency bridge, followed by Git).
3. `git revert` of B1, plus Flux.

There is no state, so no snapshot is needed. The keys stay in 1Password.

Script `hack/ops/chg-2026-10-19-002-wg443-verify.sh` runs T1+T2 after B2. It does step 1+2 by itself if:
- any negative test succeeds;
- the canary handshake is not < 60 s within 10 min;
- envoy-internal or HA regress (T6).

## 8. Validation plan (evidence write-once into `ops/evidence/chg-2026-10-19-002-wireguard-443/`)

**Nothing here needs the owner.**

- **V0 (read-only):**
  - rest/portforward: no UDP 443 on any WAN, and the list is unchanged from M6;
  - External policies unchanged;
  - Lab/Hotspot/Dmz->Internal = BLOCK;
  - 172.16.2.234 is free: not in `stat/sta`, not in any Service, not in the repo;
  - a throwaway pod with NET_ADMIN on node01 runs `ip link add wg0 type wireguard` successfully. This proves that Talos 1.12.6 kernel WG is present (UNVERIFIED today).
- **B1 check:**
  - pod Ready on node01;
  - `wg show wg0 peers | wc -l` = 5;
  - exporter `wireguard_latest_handshake_seconds` is scraped;
  - Lease `cilium-l2announce-remote-access-wg443` holder = node01;
  - the lease holders of every other LB service are unchanged (before/after diff).
- **T1 in-cluster canary** (CronJob in `remote-access`, every 15 min, NET_ADMIN client to 172.16.2.234:443).
  - Handshake < 30 s.
  - Positive:
    - `dig @172.16.2.1` of an internal name;
    - `curl https://<internal-host>` via .241 returns 200;
    - `curl http://172.16.2.237:8123/` returns 200.
  - **Negative, each must time out:**
    - 172.16.2.1 tcp 22/443/8443;
    - 172.16.2.240 tcp 6443/50000;
    - 172.16.2.246 tcp 5001/445;
    - 172.16.2.81 tcp 10250;
    - 172.16.6.9 tcp 443 + icmp;
    - 192.168.2.1 icmp;
    - 1.1.1.1 tcp 443;
    - 10.250.12.2 icmp (peer-to-peer).
  - Hubble shows a policy drop for each one.
- **T2 after enabling:**
  - the forward reads back udp, wan2, dport 443, fwd .234;
  - an auto-allow policy exists for exactly that;
  - no TCP 443 appears anywhere;
  - External->Gateway is unchanged;
  - UDM health is ok.
- **T3 external canary** (GitHub-hosted runner, `workflow_dispatch` + daily schedule, wireguard-tools, peer canary-external -> `<kpn-wan-ip>:443`):
  - handshake, and ping 10.250.12.1;
  - the forward hit counter rises;
  - server-side `wg show` endpoint for that peer is a non-RFC1918 address (first octet only in evidence). This proves source preservation. If SNAT happened, the CNP drops the packet and T3 fails, which is fail-closed.
  - It is a real internet path. A hairpin from a cluster pod over the KPN WAN is **not** an outside test: the UDM delivers its own WAN address locally, so the packet never leaves the box. It would also need a private source admitted into the CNP, so it is dropped from the plan.
- **T4 hotel canary** (ops-build on the MacBook, scripted and self-disabling as for M1/M3): the T1 positive and negative set from the MacBook peer. This is the only test that answers F6 (the hotel may also block UDP 443).
- **T5 drill:**
  - forward off -> T3 times out, then back on;
  - scale 0 -> the canary alert fires (silent at night per AGR-074), then scale 1 -> it clears.
- **T6 no collateral:**
  - envoy-internal and HA 200 from the LAN;
  - Plex and NAS forwards unchanged;
  - L2 leases stable.

**Monitoring:**
- `WG443Down`: no ready replica, or exporter `up == 0` for 10 m, severity critical.
- `WG443CanaryStale`: `time() - wireguard_latest_handshake_seconds{friendly_name="canary-incluster"} > 1800`, severity critical. This also catches a Cilium/Talos bump that breaks the path, because Renovate moves both.
- `WG443ExternalStale`: > 26 h, routed **explicitly to the daily digest**. A plain warning reaches nobody (memory `alertmanager-warning-blackhole`).
- Real peers' handshake age goes on a dashboard only, because idle peers are normal.

## 9. Version constraints and risks

- **Cilium 1.19.4:**
  - L2 announcements are beta;
  - no eTP Local;
  - no DSR;
  - source-IP verification stays on, which is why the pod masquerades;
  - any Cilium bump re-runs T1 (the CronJob does that by itself).
- **Talos 1.12.6:** kernel WG must be in the schematic (V0). No KubeSpan conflict.
- **UniFi:** 10.6.106 is on the RC channel and auto-upgrades, so the forward API can drift. Every write gets a GET read-back, and the controller may refuse a 443 forward just as it refused the server (P0).
- **R1:** node01 is a single point of failure. The fix is one commit that moves both the nodeSelector and the L2 nodeSelector.
- **R2:** editing `l2-policy` touches every LB service. T6 bounds it.
- **R3:** UDP 443 is not guaranteed through hotel filters (F6). WireGuard has no TCP fallback.

## 10. Open questions

- **Q1 (Argus):** is the CNP `toEntities [host, remote-node]` tcp 8123 for hostNetwork HA acceptable, or should peers reach HA via envoy-internal only and drop 8123?
- **Q2 (Argus):** is the canary-external key acceptable as a GitHub Actions secret on the public repo? It is zero-scope and only usable via `workflow_dispatch`/schedule, and forks get no secrets. The alternative is no unattended outside test, with T4 as the only one.
- **Q3 (Larry/ops-build):** can ops-build install a WG profile on the MacBook without the owner, through `wg-quick` with brew and sudo? If not, T4 waits for the owner's own first use and the change stays open.
- **Q4 (Argus):** privileged sysctl init container vs Talos `allowedUnsafeSysctls`.
- **Q5 (team):** split tunnel (the pick) vs full tunnel. Full tunnel makes the cluster an internet exit and needs a CNP world allow. Does the client-material route (GL-022 §5.2) require full tunnel?
- **Q6:** confirm 10.250.12.0/24 and 172.16.2.234.
- **Q7 (later):** a TCP 443 fallback (e.g. wstunnel) if T4 shows UDP 443 is blocked too. That is a separate design.
