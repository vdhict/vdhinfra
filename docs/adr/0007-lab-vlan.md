# 0007: LAB VLAN for temporary labs, attached via a host VLAN link and Multus macvlan

Status: proposed (revision 2, 2026-10-05, chg-2026-10-05-011; revision 1 = chg-2026-10-05-007)
Date: 2026-10-05
Decision-makers: user (via myPKA orchestrator, prikbord f5a8), infra-ops, udm-engineer, k8s-engineer, security-engineer
Design: `docs/design/lab-vlan.md`

## Context

Non-family lab workloads need internet egress, and the UDM firewall must keep them away from the home network. The first of them is the Passkey Point Entra/FIDO2 lab, which must be gone by 2026-10-31. The UniFi side was built on 2026-10-05 (chg-2026-10-05-008): LAB-VLAN 60 172.16.6.0/24, zone `Lab`, and 13 policies.

Revision 1 put a `vlan` CNI link inside the pod netns so that Talos would not be touched. Source analysis of Cilium 1.19.4 showed this cannot pass. `bpf_host` drops every VLAN-tagged frame on a native device unless a link with that VID exists **in the host netns** when the agent starts and the VID is listed in `--vlan-bpf-bypass`. Allowing all VIDs (`[0]`) is refused (Argus K6). The workers have a single NIC and carry family-critical pods: z2m, zwave, postgres, Flux and envoy.

## Decision

On node02 and node03 only, Talos creates a host VLAN link `enp89s0.60`. It is an explicit per-node `VLANConfig` patch, because talhelper's `vlans:` would name it `ethSel0.60`. The link has **no IPv4 address, no route, no DHCP document, and IPv6 disabled by sysctl**. It is applied live with `--mode=try`, then `no-reboot`, one node at a time. After that, Cilium gets `bpf.vlanBypass: [60]` (exactly 60), a rolling agent restart with maxUnavailable 1, and the L2 announcement policy is pinned to `enp89s0`/`enp2s0`. Lab pods then join through Multus thin with a `macvlan` (bridge) NAD on enp89s0.60, a locally-administered MAC set by `tuning`, and Argus K1-K5 unchanged. The work runs over two weekday mornings, outside 17:00-22:00: day 1 is Talos and Cilium, day 2 is Multus, the lab namespace and E2E. node01 and the control planes never get the link.

## Consequences

- Enables: UDM-enforced isolation, provable with pcaps of tagged frames and policy hit counters. There is no per-node pod limit. Only VID 60 passes the Cilium filter, so another VID still drops even if a NAD slips through.
- Constrains: Talos now owns a LAB link on two workers. It must never get an address, because Cilium would then adopt it and the node would gain L3 on LAB. Traffic inside LAB, between pods and lab clients, is policed by neither Cilium nor the UDM. Cilium and Hubble do not see `net1`. The NAD/VAP must widen to one NAD per static IP before Passkey Point (web .10, api .11).
- Owes: Multus as a new CNI component on two nodes. IPv6-disable persistence after a reboot is unproven, so V1/V3 go into the node02/03 reboot/upgrade checklist. Teardown is in reverse: lab, Multus, Cilium `[]`, Talos link, UniFi. Passkey Point placement still waits on B1 (image), B2 (1P item) and B3 (Entra hostname). Teardown is due 2026-10-29.

## Related

- Evidence: `ops/evidence/chg-2026-10-05-009/v6-vlan-filter-analysis.txt`. Changes chg-2026-10-05-007/008/009/010/011. inc-2026-10-05-002 (never use CCNP port-range denies)
- CMDB `net.vlan.lab`, `net.firewall.zone.lab`, `k8s.cni.multus`, `k8s.ns.lab-passkey`, `app.passkey-point-lab`
- Memory: `udm-dns-interception`, `unifi-aaaa-static-dns-footgun`, `vendor-images-only`, `flux-deploys-from-main`, `project_bgp_ipv6_roadmap`
