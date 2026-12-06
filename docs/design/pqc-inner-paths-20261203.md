# PQC inner paths (chg-2026-12-03-004, tsk-2026-12-03-977)

## Items 4 and 6: cluster and LAN paths (k8s-engineer / Heph)

Everything below was measured read-only on 2026-12-03 between 17:50Z and 17:55Z, from the Mini (OpenSSL 4.1.0, OpenSSH 10.5p1).
Control port 172.16.2.241:443 was open during the run.
Evidence is in `ops/evidence/chg-2026-12-03-004/`:
- `01-pqc-inner-paths-probe-20261203T1753Z.txt`: LAN handshakes.
- `02-cluster-side-tls-20261203T1753Z.txt`: Envoy stats, Cilium state and policies.
- `03-talos-go-and-backend-count-20261203T1754Z.txt`: Talos Go versions and the backend count.

"PQ" means the handshake negotiated the hybrid group X25519MLKEM768 (for SSH, the kex mlkem768x25519-sha256).

### 1. Envoy Gateway to backends

- **Versions:** Envoy 1.40.2 (BoringSSL) and Envoy Gateway v1.10.0. No `ecdhCurves` is set in the EnvoyProxy, ClientTrafficPolicy or BackendTrafficPolicy, so Envoy uses its default groups.
- **Backend TLS:** of the 37 HTTPRoute backendRefs, only 2 use TLS to the backend, through a BackendTLSPolicy:
  - `studio-ai` goes to the Studio Caddy (172.16.2.200:443). Envoy's own counter `ssl.curves.X25519MLKEM768` shows 3+1 upstream handshakes, all **PQ**. So Envoy already offers ML-KEM upstream by default, and the Studio accepts it.
  - `synology-nas` goes to DSM (172.16.2.246:5001). The counter shows `ssl.curves.X25519` for 2+2 handshakes: **classic**. The limit is on the DSM side, because DSM refuses an ML-KEM-only ClientHello (alert 40).
- **Plain HTTP backends:** the other 35 backends are plain HTTP inside the cluster, from pod to pod. Because Cilium encryption is off (section 2), that traffic crosses the LAN between nodes unencrypted.
- **Downstream listeners (confirmed PQ):** all four gateways (internal .241, external .243, forge .251, gezin .253) negotiate X25519MLKEM768 for a modern client. On envoy-internal, about 82% of real handshakes since the pods started are PQ: 82,098 + 83,166 PQ against 18,802 + 18,718 X25519, and 1,757 + 1,888 were TLS 1.2. The X25519 remainder is clients that do not offer ML-KEM, such as apps and IoT devices. The server cannot fix that.
- **cloudflared to envoy-external (finding):** this origin hop is classic X25519. `TUNNEL_POST_QUANTUM=true` only covers the tunnel from Cloudflare's edge to cloudflared. The origin hop also has `noTLSVerify: true`.

**Proposal:**
- (a) **NAS:** accept it as classic-accepted, and recheck after each DSM update. The probe tracks it.
- (b) **Plain HTTP backends:** do not convert 35 backends to TLS one by one. Fix this at the transport layer instead (section 2). The exception is anything that carries secrets in transit (section 5).
- (c) **cloudflared:** low priority. Check whether a cloudflared release lets the origin hop use Go's default curves. Remove `noTLSVerify` as a separate hardening item.
- (d) **No `ecdhCurves` override for now.** The defaults already prefer ML-KEM. Forcing PQ-only would break the roughly 18% of clients that are classic.

### 2. Node-to-node (Cilium)

`cilium-dbg encrypt status` reports **Encryption: Disabled** on Cilium 1.19.8. Neither WireGuard nor IPsec is on, so pod-to-pod traffic between nodes crosses the 172.16.2.0/23 LAN unencrypted.

Assessment of the options:
- **WireGuard:** Cilium's WireGuard mode uses the Noise IK handshake with X25519 only, and Cilium does not expose WireGuard's optional PSK. It is not PQ: recorded traffic could be decrypted later with a quantum computer. It would still be a large improvement over plaintext.
- **IPsec:** Cilium's IPsec has no IKE. It uses static symmetric keys from the `cilium-ipsec-keys` Secret, for example `rfc4106(gcm(aes))` with a 256-bit key. With no asymmetric key exchange, there is nothing for a quantum computer to break later. The quantum risk reduces to protecting and rotating that Secret, which is distributed over the API and etcd, both PQ (section 4).
  - Costs: CPU on the N150 control-plane nodes, a lower MTU, manual key rotation, and a high-risk Cilium change.

**Proposal:** if inner-path confidentiality is wanted, IPsec with a 256-bit GCM key and a documented rotation is the only option that is actually PQ. WireGuard is better than nothing, but not PQ.
- This is a high-risk Cilium change that needs a canary node, a rollback plan and a performance baseline.
- Recommendation: decide this explicitly. Until then, record "inner LAN plaintext" as an accepted risk, given the threat model (one trusted L2 segment, with IoT isolated in its own zone).

### 3. Home Assistant

- **Current location:** HA is the LB 172.16.2.237:8123 and `hass.bluejungle.net` through envoy-internal. The address 172.16.2.121 is outdated.
- **TLS:** the LB port is **plain HTTP**. The probe found no TLS handshake, and `manifest.json` returned HTTP 200. The path from Envoy to HA is also plain HTTP (no BackendTLSPolicy). Users who come through `hass.` get PQ up to Envoy.

**Proposal:** close the direct HTTP LB, or limit it to the clients that really need it (inventory first, because the companion apps and kiosk may use it). That leaves Envoy (PQ) as the only entry point. The Envoy-to-HA hop is then covered by the section 2 decision.

### 4. Talos API, k8s API, etcd, kubelet

All of these measured **PQ** from the LAN:
- k8s API on the VIP, 6443;
- Talos apid on 50000 (cp1, cp2, cp3);
- etcd client 2379 and peer 2380 on cp1;
- kubelet 10250 on node01.

Versions: kube-apiserver v1.35.3 (go1.25.7), Talos v1.12.6 (go1.25.8). Go 1.24 and later offer X25519MLKEM768 by default when an application does not pin its curves.

The client side of the etcd peer connections and of apiserver-to-kubelet is **inferred** to be PQ, not measured: same Go build and Go's default curve list. Proving it would need a packet capture on the node.

**Proposal:** nothing to change. Keep these endpoints in the weekly probe so that a future pin to classic curves shows up.

### 5. Other LAN endpoints

| Endpoint | Group negotiated | Proposal |
|---|---|---|
| Synology DSM 172.16.2.246:5001 | X25519 (refuses ML-KEM-only) | classic-accepted; recheck after each DSM update |
| PiKVM 172.16.3.115:443 | X25519MLKEM768 | keep in probe |
| UDM 172.16.2.1:443 | X25519MLKEM768 | keep in probe |
| Forge web via envoy-forge .251:443 | X25519MLKEM768 | keep in probe |
| Forge SSH 172.16.2.248:22 (Go SSH) | kex mlkem768x25519-sha256 | keep in probe (ssh check) |
| Studio Caddy 172.16.2.200:443 | X25519MLKEM768 | keep in probe |
| Headscale 172.16.2.249:443 | X25519MLKEM768 | keep in probe |
| tesla-http-proxy 172.16.2.247:443 | X25519 (refuses ML-KEM-only) | the app pins classic curves; check upstream, classic-accepted until then |
| MinIO S3 172.16.2.245:9000 | plain HTTP | Kopia repositories are encrypted on the client side, so plaintext transport exposes metadata, not data. Low priority. Long-term option: TLS on MinIO, or only in-cluster access |
| 1Password Connect (in-cluster `http://onepassword-connect.security.svc`:80) | plain HTTP | **Most relevant finding:** ExternalSecrets fetches secrets over plain HTTP, and with Cilium encryption off they cross the LAN unencrypted whenever ESO and Connect run on different nodes. Proposal: give Connect TLS (cert-manager internal CA) or pin ESO and Connect to the same node, or use the section 2 IPsec decision |
| Grafana | through envoy-internal (PQ); backend HTTP | covered by section 1 |
| HA LB 172.16.2.237:8123 | plain HTTP | see section 3 |

### 6. Design: weekly PQC probe (not deployed)

**Where:** a launchd job on the Mini, not an in-cluster CronJob.
- The probe has to measure from the home network itself, as a device on it would. That covers the UDM, the DSM, the PiKVM and the Studio, which sit outside the cluster.
- It needs OpenSSL 3.5 or later; the Mini has 4.1.0.
- Mini local-network privacy is fine: `openssl` and `nc` are allowed, while python and `/dev/tcp` are avoided.

**Files (in the repo, not active):**
- `hack/pqc-probe/endpoints.tsv`: the endpoint list, with columns `name host port sni expect note`.
- `hack/pqc-probe/probe.sh`: the probe used for the 01 evidence, using `nc -z` and two `openssl s_client` handshakes, one with the default offer and one ML-KEM-only.

`expect` takes one of these values:
- `pq`: alert if the handshake does not negotiate X25519MLKEM768.
- `classic-accepted`: alert only if the result changes.
- `plain`: alert if TLS appears or the port closes.
- `ssh-pq`: alert if the kex is not mlkem768x25519 or sntrup761x25519.

**Schedule and flow:**
- **When:** weekly, Monday at 10:00 local time (daytime).
- **Control port first:** 172.16.2.241:443. If it is closed, the run is "probe blind": one ntfy message and no endpoint verdicts.
- **Discovery:** list LB services and Gateway listener IPs with `kubectl get svc -A --field-selector spec.type=LoadBalancer` and `kubectl get gateway -A`, plus HTTPRoute hostnames.
  - An LB IP, or a TLS port on one, that is not in `endpoints.tsv` is reported as "new endpoint, not classified", together with its measured group.
  - A new HTTPRoute hostname is probed through its gateway with its SNI.
- **Envoy regression check:** read `ssl.curves.*` per gateway pod through the admin port-forward, and compare against last week.
  - Alert if the PQ share on envoy-internal drops below 60%. The baseline is 82% on 2026-12-03.
  - Alert on any upstream cluster with `ssl.curves.X25519` that is not on the classic-accepted list.
- **Output:**
  - write-once `ops/evidence/pqc-probe/<YYYYMMDDTHHMMZ>.txt` (`date -u`);
  - one change-log line per run;
  - ntfy topic `pka-team`, only on a deviation.
  - Night silence (AGR-074): the job never runs from 23:00 to 07:00, and a message that would fall in that window is sent without sound and carried in the morning digest.
  - Missing or broken tooling, such as OpenSSL older than 3.5, counts as a deviation and is not reported as a pass.
- **Rollout:** the job is a new runbook/guard, so it gets one Argus review (AGR-109) before it is loaded in launchd.

— Heph
