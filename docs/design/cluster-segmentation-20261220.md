# Cluster segmentation: Cilium policy first, Multus only for a proven L2 need

- Status: proposed (2026-12-20). Card tsk-2026-10-05-017. Author: Heph. Reader: Argus (one review, GL-025).
- Replaces the open question "Multus for the cluster" from 2026-10-05. Every figure below was measured live on 2026-12-20 unless marked UNVERIFIED.

## 1. What is live (measured)

| Fact | Measurement |
|---|---|
| Multus is not installed | no NetworkAttachmentDefinition CRD; the LAB (docs/design/lab-vlan.md) was torn down |
| Cilium policy engine is on, Hubble relay and UI run | `enable-hubble=true`, hubble-relay and hubble-ui Running |
| Namespaces that already have CiliumNetworkPolicies | family-ai 23, mypka 11, vikunja 5, passkey-point-e2e 5, lab-* 15, cursus-gast 4, ntfy 3, ha-twin 3, devtenant-* 6, renovate 2, pp-ci 2, observability 2, network 2, jellyfin 2, ha-zones 2, family 2, dispatcharr 2, pka-overzicht 1 |
| Cluster-wide policies | `mypka-tenant-egress-boundary`, `printer-subnet-egress-deny` |
| Namespaces with running pods and NO policy | database (10 pods), security (10), storage (5), devtools (3), media (5), tools (2), system (5), aiops-selftest (1), home-automation (12), flux-system (6), cert-manager (3), gpu-system (4), kube-system (30), rook-ceph (30) |
| Pods on the host network | home-assistant, esphome, music-assistant (home-automation), Cilium, control plane, node-exporter |

## 2. Decision

1. **No Multus now.** The 2026-10-05 reason was "more separation inside the cluster". Separation inside the cluster is a policy
   problem (who may talk to whom), and Cilium policy does it without a second CNI. Multus only gives a pod an extra L2 interface.
   The one case that needs L2 reach, IoT discovery, is already served by `hostNetwork` on Home Assistant and its neighbours.
   The only designed Multus use (macvlan on `enp89s0.60` for the LAB, docs/design/lab-vlan.md) has no tenant today.
   Re-open Multus when a pod needs L2 in a VLAN that hostNetwork cannot give; the LAB design stays the starting point.
2. **Segments are namespace groups, enforced by policy** (section 3).
3. **Enforce in two steps per namespace:** policy in audit mode while Hubble records drops, enforce only when 48 hours show zero
   unexpected drops. One namespace per change, smallest and least critical first.

## 3. Segments

| Segment | Namespaces | Today | Proposal |
|---|---|---|---|
| Platform core | kube-system, flux-system, cert-manager, rook-ceph, gpu-system, system | no policy | **No default deny.** CNI, CSI and API traffic runs over the host and node entities; a mistake here takes the cluster down. Revisit with host firewall policy, not in this proposal |
| Data and secrets | database, security, storage, devtools | no policy | **Default deny ingress**, allow lists per consumer namespace from Hubble flows. This is the segment where separation pays: Postgres, the secrets operator, the backup store and the forge |
| Home and IoT | home-automation, ha-zones, ha-twin | ha-zones, ha-twin have policy; home-automation none | Keep hostNetwork pods as they are (a policy cannot select them, ar-022). Policy on the non-hostNetwork pods of home-automation only (mosquitto, zigbee2mqtt, zwave-js-ui, node-red), ingress from HA and the gateway |
| Family and media | family, family-ai, media, jellyfin, dispatcharr, vikunja, ntfy | all but media have policy | Add policy to media (5 pods); review the rest for an explicit egress allow list |
| myPKA workloads | mypka, pka-overzicht | policy plus cluster-wide egress boundary | Done; keep |
| Labs and dev tenant | lab-*, devtenant-*, passkey-point-e2e, pp-ci | policy | Done; keep |
| Tools | tools, aiops-selftest | no policy | Smallest namespaces: use them as the canary for the method |

## 4. Order, risk, rollback (AGR-082, GL-025: snapshot, canary, rollback, read-back)

| Step | Change | Risk | Rollback |
|---|---|---|---|
| S0 | Hubble flow capture 7 days for the unpoliced namespaces; write the per-namespace allow list from real flows | none (read only) | n/a |
| S1 | `tools` and `aiops-selftest`: policy, audit mode 48 h, enforce | low | revert one commit, Flux applies |
| S2 | `media` | low | same |
| S3 | `home-automation` non-hostNetwork pods | medium (HA canary) | same; the Track F canary (HA 200, zigbee2mqtt online) is the read-back |
| S4 | `devtools` (forge), then `security`, then `database` | high | same; read-back is the backup and barman checks, the forge push test, ESO sync |
| S5 | `storage` last (VolSync movers, barman, Kopia, the backup store) | high | same; read-back is one green backup and one restore drill per consumer class |

No nightly window is required (AGR-082). Do not start a step while a Track F step runs (ops lock `cluster-track-f`), and never use
a `toPorts` deny range that ends at 65535 (crashes the node-local Envoy in Cilium 1.19.4, inc-2026-10-05-002).

## 5. Checklist for Argus

- Default deny never lands before its audit window shows zero unexpected drops.
- No policy that blocks DNS to kube-dns, the API server or the node entities for the namespace.
- Allow lists name namespaces and labels, not IP ranges, except the NAS and UniFi ranges that cannot be selected.
- Each step is one commit and one change-log line, reverted by one commit.

## 6. Out of scope

Host firewall policy for the platform core, UniFi VLAN changes, and any new L2 attachment (Multus).
