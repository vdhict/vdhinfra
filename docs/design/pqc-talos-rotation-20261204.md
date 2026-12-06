# PQC addendum: rotating the Talos CAs and machine secrets (rank 2 of pqc-sops-age1pq-20261203.md)

- Change: chg-2026-12-03-004 (tsk-2026-12-03-977), item 2, rank 2. Author: k8s-engineer (Heph), 2026-12-04T04:45Z. Write-once.
- Status: plan only. Nothing run, no cluster write, no secret read or printed. Needs Sander to pick the window.
- Inputs measured 2026-12-04: `kubernetes/main/talos/talenv.yaml` talosVersion v1.12.6, kubernetes v1.35.3;
  mise talosctl 1.13.5 (`talosctl rotate-ca --help` read from it); Talos API access from k8s allowed only for
  namespace `system-upgrade` (no app deployed there); kubeconfig/talosconfig locations listed in section 5.

## 1. What is gained

`talos/talsecret.sops.yaml` has been in public git since 2026-03-14, encrypted to the single X25519 recipient
`age1dfs2z6es…`. Anyone who keeps a copy and later breaks X25519 (harvest now, decrypt later) gets the keys that
own this cluster: the Talos OS CA (mint an `os:admin` talosconfig), the Kubernetes CA and aggregator CA (mint an
admin client certificate or a front-proxy identity), the etcd CA (mint an etcd client certificate; port 2379 listens
on the control-plane LAN addresses), the service-account signing key (mint a token for any ServiceAccount),
the secretbox key (decrypt Secrets in any etcd copy) and the join tokens. The CAs are valid until 2036.

The age1pq move (B1–B7) protects only NEW ciphertext. Rotation is what makes the harvested copies worthless:
afterwards the public history holds only values that no node trusts any more. The new values are written only into
the PQ-only `talsecret.sops.yaml`, which is why **B7 must be done before this window**.

## 2. What can be rotated in place, and how

| Secret (talsecret field) | In place? | Mechanism | Impact |
|---|---|---|---|
| Talos OS CA (`certs.os`) | yes | `talosctl rotate-ca --talos=true --kubernetes=false` (dry run is the default) | every talosconfig re-issued; command writes the new one with `-o` |
| Kubernetes CA (`certs.k8s`) | yes | `talosctl rotate-ca --talos=false --kubernetes=true` | rotates the API server issuing CA only; kubeconfigs re-issued; `kube-root-ca.crt` ConfigMaps follow |
| Aggregator / front-proxy CA (`certs.k8saggregator`) | yes | machine-config change on the 3 control planes (help text: "other Kubernetes PKI … by applying machine config changes") | kube-apiserver restart per CP; APIServices (metrics) re-handshake |
| Service-account key (`certs.k8sserviceaccount.key`) | yes, disruptive | machine-config change on CPs; Talos holds ONE key, so every existing SA token becomes invalid at once | pods that call the API get 401 until restarted or their projected token is refreshed; legacy token Secrets and any SA-token kubeconfig must be re-issued |
| etcd CA (`certs.etcd`) | yes, with a short control-plane outage | no Talos command; new CA in machine config applied to all 3 CPs back to back (`--mode=no-reboot`); peers only trust each other once all three carry it | Kubernetes API unavailable for minutes (quorum lost during the switch); running pods and the Cilium datapath keep working |
| secretbox key (`secrets.secretboxencryptionsecret`) | **conditional** | Talos has one secretbox and one aescbc slot. In place works only as a two-slot hop (new key in the slot Talos puts FIRST for encryption, old key still decrypting, rewrite all Secrets, drop the old key). The provider order Talos 1.12/1.13 renders is not verified yet; the test-cluster drill decides | if the hop is not possible: defer and accept. This key only matters to someone who also holds an etcd copy (disk, snapshot). Old etcd snapshots stay readable with the old key whatever we do |
| trustd token (`trustdinfo.token`), bootstrap token (`secrets.bootstraptoken`) | yes | machine-config change on all 6 nodes | only affects certificate requests and new joins; no workload impact |
| cluster secret (`cluster.secret`), cluster id (`cluster.id`) | yes | machine-config change on all 6 nodes at once | discovery membership re-registers; no KubeSpan here. `cluster.id` is an identifier, rotated only for completeness |

Nothing requires a rebuild. The only rebuild-like fallback is the etcd one: if the etcd CA switch does not converge,
recover etcd from the pre-window snapshot (`talosctl bootstrap --recover-from=<snapshot>`) on one CP with the new CA,
then rejoin the other two. A full re-install of all six nodes with a fresh `talhelper gensecret` is the last resort
(about one day) and is not planned.

**Footgun:** `rotate-ca` generates the new OS and Kubernetes CAs itself and patches the live machine configs. The new
values must then be copied from the live machine config into `talsecret.sops.yaml` (in a pipe, never printed). If not,
the next `talhelper genconfig` + `apply-node` silently puts the OLD (harvested) CA back.

## 3. Prerequisites (separate, before the window)

1. **B7 done**: `talsecret.sops.yaml` and its creation rule are PQ-only (design note section B).
2. **Version alignment**: the mise client is talosctl 1.13.5, the nodes run 1.12.6. Either upgrade the cluster to
   1.13.x first (own change, Renovate) or run the window with a pinned 1.12.6 client. Never mix.
3. **Test-cluster drill** (`just test up`, Docker Talos): every step of section 4 in order, with evidence. It must settle
   (a) the secretbox provider order and hop, (b) etcd CA convergence and the snapshot recovery path, (c) that
   `talhelper genconfig` from the updated talsecret gives no CA/secret diff against the live machine config.
4. **New values**: `talhelper gensecret` into the scratchpad, encrypted PQ-only, only the fields being rotated taken over.
   Nothing printed.

## 4. Steps in the window

Each step: dry run (where one exists) → apply → post-check → one change-log line. Red post-check = rollback of that
step and stop. Timings are estimates for planning, to be replaced by the drill's measured times.

| # | Step | Post-check | Est. |
|---|---|---|---|
| W0 | Backups: `talosctl -n 172.16.2.84 etcd snapshot` into `config/talos-backups/` (0600); copy current talosconfig, kubeconfig and the rendered machine configs (`config/talos-render`); VolSync manual trigger for the stateful apps; record `origin/main` sha. Capture one canary SA token into a 0600 file for the negative test (never printed) | snapshot size > 0 and `etcdutl snapshot status` OK; VolSync `lastSyncTime` newer than W0 start | 20 min |
| W1 | Talos OS CA: `rotate-ca --talos=true --kubernetes=false` (dry run), then `--dry-run=false -o <new talosconfig>`; copy new CA into talsecret | `talosctl version` on all 6 nodes with the new config; old talosconfig refused | 15 min |
| W2 | Kubernetes CA: same with `--talos=false --kubernetes=true`; `talosctl kubeconfig` re-issue; copy CA into talsecret | nodes Ready, `/readyz` ok, Flux 0 not-Ready, old kubeconfig refused | 30 min |
| W3 | Aggregator CA + SA key: talsecret → `talhelper genconfig` → `apply-node` CP 1, 2, 3 one at a time. Then restart, in order, only workloads that use the API: cilium + operator, coredns/k8s-gateway, flux controllers, cert-manager, external-secrets, envoy-gateway, prometheus operator, the rest | `kubectl top nodes` (aggregator path) works; canary SA token from W0 gets 401; no pod in CrashLoop; Flux 0 not-Ready; all HelmReleases Ready | 45 min |
| W4 | etcd CA: prepared `apply-node` for CP 1-2-3 back to back | `talosctl etcd members` = 3, `etcd status` healthy, `/readyz` ok | 30 min |
| W5 | secretbox (only if the drill proved the hop): slot change on CPs; rewrite all Secrets through a pipe (`kubectl get secrets -A -o json \| kubectl replace -f -`, output never shown); drop the old key | count of Secrets readable = count before; Flux and ESO Ready | 30 min |
| W6 | trustd token, bootstrap token, cluster secret/id: apply on all 6 nodes | nodes Ready, `talosctl get members` shows 6 | 20 min |
| W7 | Re-issue clients (section 5); commit PQ-only talsecret | `talhelper genconfig` diff vs live = no secret/CA diff; gitleaks 0; new talsecret decrypts with PQ key only and FAILS with X25519 | 30 min |

Total about 3h40 of work; book **5 hours** with buffer.

**Expected interruption:** workloads and the home network keep running throughout. Kubernetes API unavailable for a
few minutes in W4, briefly per CP in W2/W3. In W3 the API-using controllers restart (minutes). Home Assistant,
Zigbee/Z-Wave and media are NOT restarted unless they hold an API-using ServiceAccount token. Every person or
machine with a talosconfig or kubeconfig loses access until re-issued.

## 5. Who holds credentials that must be re-issued

| Holder | What | Re-issue |
|---|---|---|
| vdhmini01 | `~/.talos/config`, `~/Code/homelab-migration/config/talosconfig`, `~/.kube/config` (context admin@vdhinfra, client certificate) | team, in the window |
| vdhmini01, Mack | `~/.kube/mack-dev.yaml` (ServiceAccount token + CA data) | new token after W3 and new CA data after W2; handed to Mack |
| 1Password vault `home-infra` | stored kube/talos files (Argus 2026-10-25) | team overwrites with the new files |
| MacBook | any talosconfig/kubeconfig Sander keeps there (not measurable from the Mini) | Sander copies the new ones from 1Password |
| In-cluster | ServiceAccount tokens (Flux, Cilium, ESO, …) | automatic after the W3 restarts; nothing holds a Talos API credential (`system-upgrade` namespace is allowed but empty) |
| CI | GitHub workflow `build-cluster-health-image` holds no kubeconfig/talosconfig (measured) | none |

Old backup copies (`.kube/config.bak-*`, `.pre-proxy-*`) stop working; they are left as they are.

## 6. Rollback

- W1/W2: rotate-ca accepts old and new CAs until it finishes; on failure re-apply the W0 rendered machine configs per
  node with the talosconfig that still works, re-issue configs from W0 copies.
- W3/W5/W6: re-apply the W0 rendered machine configs to the affected nodes; restart the same workloads.
- W4: if etcd does not reach 3 healthy members within 10 min: recover from the W0 snapshot (`bootstrap --recover-from`)
  on CP1, then reset and rejoin CP2/CP3. Data loss window = time since W0.
- Git: the talsecret commit is the last step (W7), so `git revert` is never needed for the nodes; the repo copy is
  updated only after the cluster runs on the new values.

## 7. Proposed window (Sander picks)

- **Primary: Saturday 2026-12-12, 10:00–15:00 local**, Sander reachable by phone (not needed at the keyboard).
- **Fallback: Saturday 2026-12-19, 10:00–15:00 local.**
- Not a wifi/internet interruption, so the 01:00–06:00 rule does not bind; daytime so that a stuck etcd or a node
  that needs a power cycle can be handled with people at home.
- Go/no-go the evening before: B7 green, version alignment done, drill evidence complete. Any missing → move to the fallback.
