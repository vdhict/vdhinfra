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

## 7. Review 2026-12-20 evening (Heph, read-only measurement; supersedes section 1 where they differ)

Measured on the live cluster 2026-12-20 (kubectl, UniFi API read, no change made):

| Fact | Measurement |
|---|---|
| Cilium | v1.19.8, routing-mode native, kube-proxy replacement on, `enable-ipsec=true` (10 keys in use, 1 XfrmInError counter), `enable-l2-announcements=true`, host firewall off, policy mode `default` (no audit mode globally), Hubble drop and flow metrics on |
| L2 and pools | policies `l2-policy`, `l2-headscale`; pool `l2-pool` |
| CNPs | 98 namespaced, 2 cluster-wide; 14 namespaces with pods and none: aiops-selftest cert-manager database devtools flux-system gpu-system home-automation kube-system media rook-ceph security storage system tools |
| hostNetwork pods (bypass IPsec and CNP selection) | home-assistant, esphome, music-assistant; Cilium, control plane, node-exporter, fq-flow-limit; **and all of Rook-Ceph** (mon, mgr, mds, osd, exporters, csi nodeplugins, crashcollectors). Ceph is covered by its own msgr2 encryption (`network.connections.encryption.enabled=true`), so storage traffic is encrypted, but not by IPsec |
| Nodes | six, all in CLIENT-VLAN 172.16.2.0/23 (untagged) |
| UDM VLANs | CLIENT (untagged, 172.16.2.0/23), SERVER 10 (172.16.10.0/23), LAB 60 (172.16.6.0/24), PRINTER 70 (172.16.7.0/28), GUEST 200, IOT 250 (172.16.4.0/23); VPN nets, no pod-facing VLAN other than the node VLAN |
| Multus | not installed (0 NetworkAttachmentDefinition CRDs) |

Findings that change or sharpen the design:

1. **Multus verdict stands (AGR-026).** Cilium-native covers the segmentation need (namespace policy, L2 announcements already live for
   LoadBalancer IPs). Multus is the vendor-neutral way to give a pod a second L2 interface; the one use is IoT discovery in
   VLAN 250, today served by hostNetwork. Alternative checked for that case: Cilium egress gateway or a node VLAN sub-interface
   used by hostNetwork pods. Neither needs Multus. Re-open only on a proven L2-in-VLAN need.
2. **hostNetwork correction.** Section 1 omitted Rook-Ceph. A CNP cannot select hostNetwork pods; Ceph is protected only by msgr2
   encryption plus node-level reachability. A rook-ceph namespace policy would not bind its daemons, so rook-ceph stays in Platform core
   and the real control is host firewall policy (out of scope here, own design later).
3. **IPsec interplay.** With IPsec on, policy written against `remote-node` and `host` entities must be audited per namespace;
   the XfrmInError=1 counter is the baseline to compare before and after each step (read it with `cilium-dbg encrypt status`).
4. **Network-level separation is an option, not a need.** Nodes sit in the client VLAN with the household clients. Moving the nodes to
   SERVER-VLAN 10 is a Talos network change on every node (high risk, rolling, fundamental per AGR-072 line 6); not proposed now.
   Decision point after S5: compare the exposure of the node VLAN with the effort.

## 8. Staged plan with canary and rollback per step

Rule for every step: one namespace, one commit, one change line (`./ops/ops change new`), preview with `just main apply-ks`, check ops
lock `cluster-track-f` is free, no start in the Talos F3 hold windows (no cluster changes after 00:30 tonight; none 01:00 to 08:00
on 21-12 and 22-12). Read-back after each step: `hubble observe --verdict DROPPED --namespace <ns>` empty for the audit period, plus the
listed health check. Rollback = revert the commit and `just main sync-ks`, target under 5 minutes.

| Step | Scope | Canary | Gate to next | Rollback trigger |
|---|---|---|---|---|
| S0 (ready now, read only) | Prometheus `hubble_drop_total` plus 7 days of `hubble observe` exports per unpoliced namespace into `docs/design/` data file; draft allow list | none needed | allow list per namespace reviewed by Argus once | n/a |
| S1 | tools, aiops-selftest: CNP in audit by the route fixed in section 9 condition 1 (not an annotation, none exists), 48 h, then enforce | the namespace itself (3 pods) | 0 unexpected drops in 48 h | any Hubble DROPPED to a legit peer |
| S2 | media (5 pods) | one pod first by label, then all | Jellyfin playback and dispatcharr reachable | same |
| S3 | home-automation non-host pods | zigbee2mqtt or mosquitto first; HA is never in the blast radius (host network) | HA 200, zigbee2mqtt online, MQTT messages flowing | HA entity unavailable > 2 min |
| S4a | devtools (forge) | forge push test from the Mini | push and pull OK, CI runner reaches it | failed push |
| S4b | security (ESO, secrets) | ExternalSecret sync of one test secret | all ExternalSecrets Ready | any SecretSyncedError |
| S4c | database (Postgres, barman) | read-only app first | barman archive and app queries OK | pg connection errors |
| S5 | storage (VolSync, Kopia) | one backup job | one green backup plus restore drill | failed mover |
| S6 | decision on host firewall policy and node VLAN | design only | Sander only if a fundamental change is proposed (named stop 6) | n/a |

Earliest sensible start for S1: 2026-12-22 after 08:00, or 21-12 daytime if the Track F lock is free; S0 can start immediately.

## 9. Conditions from the Argus review (GO WITH CONDITIONS, 2026-12-20)

S0 and S1 to S3 may proceed. S4 and S5 start only with all six conditions below in force. Measured by Argus on the live cluster
(read only): global policy-audit-mode off, host firewall off, hostNetwork pods home-automation 3, kube-system 22, rook-ceph 24,
observability 6, 2 cluster-wide CNPs, 6 validating webhooks.

1. **Audit mode.** The "policy-audit-mode endpoint annotation" named in section 8 does not exist; that claim is withdrawn. Audit is either
   global (agent flag `policy-audit-mode`, touches the whole cluster) or per endpoint with `cilium-dbg endpoint config PolicyAuditMode=Enabled`,
   which does not survive a pod restart. Pick one route per namespace and record it in the change line. Without working audit, "48 hours
   zero drops" is an empty check: first prove on the canary (`tools`) that an audit verdict shows up in Hubble.
2. **Allowlist entities.** Audit shows only what the existing policy blocks; a new default deny becomes a deny only on enforce. Every
   allowlist therefore includes the entities `host`, `remote-node` and `kube-apiserver`, and never leans on pod IP or node IP (Talos
   upgrades move hostNetwork and node entities).
3. **Webhook ingress.** `external-secrets-webhook` (security), `cert-manager-webhook`, `cloudnative-pg` and `snapshot-controller` keep ingress
   from `kube-apiserver`. S4b and S4c gain the test: apply an ExternalSecret and a Cluster change; both must go through.
4. **DNS, API and Talos.** Every policy has an egress rule to kube-dns (port 53 UDP and TCP, plus the DNS-proxy rule when FQDN rules are used)
   and to `kube-apiserver`. flux-system, cert-manager and kube-system stay outside this proposal. S4 and S5 never start inside a Talos
   upgrade window, nor during the rolling node restarts (Postgres, minio and onepassword-connect change node then).
5. **Secrets path.** `onepassword-connect` needs ingress from external-secrets and egress to the internet on 443; authelia and lldap need
   ingress from the gateway in `network`. Allowlists only from S0 flows, and the egress of `security` is tested explicitly: ESO without
   a route to Connect is a silent secrets outage.
6. **S0 privacy.** Capture flow metadata only (namespace, pod labels, port, verdict); no L7, no payload, no DNS query content. Hubble L7
   visibility and DNS names stay off. Raw exports are kept private (mode 600, outside this public repo); pod names and destination
   FQDNs from family-ai, family and mypka are never stored in the repo. family-ai is not among the 14 and is not captured. Commit only
   the summarised allowlist per unpoliced namespace.

Rollback and order, additions:

- **Snapshot first.** Before S4 and S5 take a snapshot or a VolSync run of the affected data (AGR-082), as the extra read-back.
- **Emergency path.** A failed allowlist in `security` can block the Flux revert itself if the revert cannot get ESO-fed secrets. Keep a manual
  route: `kubectl delete cnp <name> -n <ns>` (or delete all CNPs this change added), then revert the commit afterwards.
- **Order.** Security before database. The forge (S4a) is the CI and Flux source, so the forge push test from the Mini is a hard gate
  for S4a and stays a gate for every later step. S4a before S4b stays riskier than the reverse; decide at S4 with the push test in hand.
- **Host firewall.** Node level is the uncovered layer (Ceph msgr2 encrypts; HA, ESPHome and music-assistant are LAN reachable). Accepted
  for now as ar-026 in `ops/accepted_risks.yaml`; the design is a separate card (S6), first candidate Talos ingress firewall. Written: `docs/design/host-firewall-20261220.md` (card tsk-2026-12-20-506; Cilium host firewall rejected while IPsec is on, Talos firewall gated by an ESP test).
