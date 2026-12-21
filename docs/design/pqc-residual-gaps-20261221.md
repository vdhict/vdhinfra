# PQC inner paths: end state and residual gaps (tsk-2026-12-20-111, spoor B)

Measured 2026-12-21 00:08 to 00:15 CET, read-only, from the Mini. Nothing was applied. "PQ" means X25519MLKEM768 (TLS) or
mlkem768x25519-sha256 (SSH). Cilium IPsec and Ceph msgr2 use symmetric keys only, so there is no key exchange to break later.

## End state

| Path | Status | Evidence (measured) | Residual |
|---|---|---|---|
| Pod to pod between nodes | Cilium IPsec rfc4106(gcm(aes)), per-tunnel keys, on 6 of 6 nodes | `cilium-dbg encrypt status` Encryption: IPsec on all 6; `ip xfrm state` 10 states per node (30 directed pairs, all with packets, node03 to node01 56 GB); node NIC capture shows ESP 9491 packets and no plaintext marker on pod-to-pod flows | state_protocol error counter grows in bursts (see below); hostNetwork backends below |
| Envoy to pod backends (33 of 38) | covered by pod IPsec | inventory script: pod-ipsec=33 | none |
| Envoy to TLS backends (2) | BackendTLSPolicy: studio-ai PQ; synology-nas classic | probe: studio-caddy PQ, synology-dsm X25519, mlkem-only refused | DSM is classic only (device limit) |
| Envoy to hostNetwork backends (3) | plain HTTP, NOT covered by IPsec when the hop crosses nodes | marker `PQC-MARKER-PLAINTEXT` seen in clear on node01 and node03 NIC: 10.42.4.111 (envoy node01) to 172.16.2.83:8123 (HA), 10.42.2.183 (envoy node03) to 172.16.2.81:6052 (ESPHome) and :8095 (music-assistant) | gap, options below |
| ESO to 1Password Connect | TLS X25519MLKEM768, plus pod IPsec | s_client to Connect pod: PQ offer and default offer both X25519MLKEM768; 4 ClusterSecretStores and 6 SecretStores Ready; 118 ExternalSecrets, 2 not Ready (equal to baseline) | none |
| Ceph msgr2 | secure mode on all 6 options (ms_client, ms_cluster, ms_service, ms_mon_*), rbd_default_map_options ms_mode=secure | `ceph config dump`; running config of mon.a, osd.0, mds a is secure; HEALTH_OK, 81 pgs active+clean | AES-128-GCM (Ceph cannot do 256): Grover leaves about 64 bit quantum strength. Existing CephFS kernel mounts stay prefer-crc (server forces secure). Ceph traffic is hostNetwork (mon 3300 on node IPs): its protection is msgr2 itself, not Cilium |
| Talos apid 50000 (3 cp), etcd 2379 and 2380, kubelet 10250, kube-apiserver 6443 | PQ | probe dry run VERDICT PASS: default and ML-KEM-only both X25519MLKEM768 on all of them | client side of etcd peer and apiserver to kubelet is inferred (same Go build), not captured |
| Other LAN | see probe | 38 endpoints, 0 deviations, 3 unclassified UDP ports (headscale 3478, vector 514 and 1514) | DSM classic, tesla-http-proxy classic, plex classic, MinIO/HA LB/postgres/mosquitto plain |

### xfrm error counters (answer to "did they grow")

The 12:45 note had 164, 978, 11, 2, 4 (cumulative). Now (`/proc/net/xfrm_stat` and `cilium-dbg encrypt status`):

| node | XfrmInStateProtoError | other |
|---|---|---|
| node01 | 240725 at 00:09, 245215 at 00:14 (still growing) | InError 13 |
| node02 | 4995 (flat) | InError 12 |
| node03 | 20508 (flat in the last hour) | InNoStates 164 |
| master01/02/03 | 0 | NoStates 2, InError 1, NoStates 11 |

Prometheus (`cilium_ipsec_xfrm_error{error="state_protocol"}`, hourly): node01 15302 to 240725 and node03 263 to 20508 over 12 h,
in bursts (node01 up to about 20k per 10 min, quiet for the last 3 hours before this run, then growing again). Not measured:
the cause. Hypothesis (derived, unproven): ESP packets that fail the state or integrity check under reordering or during
bursts of heavy node01 to node03 traffic (56 GB on that pair). Impact: node TCP retransmit rates were not conclusive
(the 10 minute and 1 hour rate queries disagreed, so no claim). Pod sweeps lose nothing (30/30 earlier). What would change the
answer: a capture on node01 matched against the error bursts, or `ip -s xfrm state` per-SA error counters. The new check
reports growth per run as WARN.

## Gap (i): hostNetwork backends outside pod IPsec

Measured facts: HA (node03, 8123), ESPHome (node01, 6052) and music-assistant (node01, 8095) run with hostNetwork and no
nodeSelector or affinity. Envoy runs 2 replicas per gateway, on node01 and node03 (no pinning). Traffic Envoy to backend
stays on the host only when both are on the same node; with two replicas and a backend on one node, about half of the
requests cross the LAN in plaintext (measured: both directions seen). Cilium IPsec only matches pod CIDR destinations; a
destination that is a node IP is not encrypted.

Cilium `encryption.nodeEncryption` (chart values.yaml v1.19 and v1.18, measured by reading the file): "This option is only
effective when encryption.type is set to wireguard". So option B does not exist for IPsec, and WireGuard cannot run next to
IPsec and is not PQ.

| Option | What | Risk | Test plan | Rollback | Needs Sander |
|---|---|---|---|---|---|
| A. Backend TLS | TLS on HA, ESPHome, music-assistant plus a BackendTLSPolicy | HA ssl_certificate affects every HA client on 8123 and the LB 172.16.2.237 (apps, kiosks, Zigbee/ESP devices); ESPHome and music-assistant have no native TLS | twin first (ha-twin) | revert HA config and route | YES (HA, family users) |
| B. nodeEncryption | not available with IPsec | n/a | n/a | n/a | n/a, rejected |
| C. Leave and document | accepted residual, tracked by `pqc-residual-check.sh` (fails on any new hostNetwork backend) | the three hops stay plaintext on a trusted L2 segment | none | none | no |
| D. Keep the hop on one node (proposed) | Envoy to a small non-hostNetwork TLS or plain proxy pod (Service in front, so Envoy to proxy is pod IPsec), proxy pod pinned by podAffinity to the backend's node so proxy to hostIP never leaves the host | HA path gets one more hop; pinning follows HA if it moves; new pod to maintain | canary on ESPHome (not family-facing) first, then music-assistant, HA last on the twin | repoint HTTPRoute backendRef to the old Service, delete proxy | YES for HA (user impact); ESPHome and music-assistant are low risk but still home-automation |
| E. Envoy pinned next to backend | EnvoyProxy affinity to nodes that host backends | all gateways share fate with one node; breaks HA of the gateway | n/a | n/a | not recommended |

Recommendation: C now (done on the branch: accepted list and check), D for ESPHome as the first canary after Sander's go,
HA only after the twin test. Option A for HA is not recommended: it changes every client.

## Gap (ii): NAS DSM backend

Measured: DSM 172.16.2.246:5001 negotiates X25519 only and refuses an ML-KEM-only ClientHello (probe, `synology-dsm` and
`nas-dsm-envoy`); Envoy to DSM is a BackendTLSPolicy hop, so confidentiality exists but not PQ. Options:
1. Accept classic and recheck after each DSM update (the probe alerts when it becomes PQ). No go needed.
2. Put an ML-KEM-capable TLS terminator (Caddy on the Studio, measured PQ on 172.16.2.200) in front of DSM on a separate
   port: Envoy to Caddy PQ, Caddy to DSM classic over the LAN. Only moves the classic hop to a Studio to NAS leg, so it
   does not remove it. Low value.
3. Reach the NAS over its own SSH/NFS path with PQ: not applicable to the web UI.
Recommendation: option 1. No Sander decision needed.

## Weekly probe (design section 6)

Exists and is loaded: LaunchAgent `com.sander.pka-pqc-probe` (Mac Mini, Monday 10:00 local), tool
`hack/pqc-probe/pqc_probe.py`, 38 endpoints in `endpoints.tsv`, evidence in `~/.local/state/pqc-probe/evidence`, log
`~/Library/Logs/pka-pqc-probe.log`. Dry run now: VERDICT PASS, 0 deviations, 3 unclassified (UDP). Its blind spot is the
inside of the cluster (IPsec, Ceph, hostNetwork backends). That is `hack/ops/pqc-residual-check.sh` (new, read-only,
tests in `hack/ops/test-pqc-residual-check.sh`). It is not scheduled yet: wiring it into the same weekly job is a roll-out
step (Argus review of the job first, AGR-109).
