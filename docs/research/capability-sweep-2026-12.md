> Snapshot of 2026-12-01 (PR 96), carried over on 2026-12-21 and not re-measured. Deployed-version claims are overtaken (for example Talos is stated as v1.12.6; the cluster now runs v1.14.8). Findings about upstream changes may still hold.

# Capability & API Retraining Sweep — 2026-12

**Scope:** monthly sweep per the Infra OPS Manager protocol. Run from a cloud checkout with NO access to the live
cluster/network/LAN and NO access to the local memory store — every fact below is either read from this repo (the
*deployed* version) or fetched live from an external, static source (the *latest* version / changelog / API surface).
Research only: no production or infra config changes. Three change classes hunted for every component: (1) new
capabilities, (2) API & documentation surface deltas — new/changed/removed endpoints, fields, auth, rate-limits — and
(3) deprecations/removals. A "Known-limitation resolution check" closes each component section, re-testing every
footgun recorded in `docs/research/`, `docs/runbooks/`, and `.claude/commands/*.md` against what shipped since.

Research delegated to seven parallel external-research subagents (one per component/group), each restricted to
read-only web research + read-only repo checks, no writes. Network sandboxing in that environment resolved
`github.com`/`raw.githubusercontent.com` reliably but blocked most vendor domains (`developer.ui.com`,
`community.ui.com`, `docs.cilium.io`, `docs.siderolabs.com`, `ceph.io`, `home-assistant.io`, `kubernetes.io`,
`fluxoperator.dev`) — each section notes where that forced a GitHub-mirror substitute instead of a first-party fetch,
per the "could not verify — needs manual render (kiosk-verify)" rule.

---

## 1. UniFi Network / UniFi OS (UDM Pro Max) — highest priority, worst offender for silent API drift

**Deployed (last live-confirmed):** UniFi Network Application **10.4.57**, UniFi OS **5.0.16** (confirmed
2026-06-13, see `docs/research/unifi-api-access-2026-06.md`). U7 Pro XGS AP firmware last confirmed **8.6.10**
(2026-05-18 stable, see `docs/research/u7-pro-xgs-firmware-2026-05.md`). **Firmware auto-upgrades — the true current
version was NOT re-verified live this sweep (no network access) and may already be newer.** Treat every version claim
below as "per the latest OpenAPI spec mirror," not "confirmed on our console."

### (a) New capabilities
- **`txPowerMode` became a readable field** (GET only, not writable) on the `Wireless radio overview` /
  `Adopted device details` schemas, added between Network API v10.4.57 and v11.0.97 — confirmed by diffing the
  official OpenAPI JSON. [raw.githubusercontent.com/opastorello/unifi-api-docs — v10.4.57 vs v11.0.97 `openapi.json`]
- **Site Manager ISP Metrics** (`GET /v1/isp-metrics/{type}`, `POST /v1/isp-metrics/{type}/query`) — WAN
  latency/uptime/bandwidth per site, Early-Access. [raw.githubusercontent.com/opastorello/unifi-api-docs —
  site-manager v1.0.0 `openapi.json`]
- Network 10.5 (STP/PPPoE MTU stability), 10.6 (Topology Spotlight, port locking, needs switch fw ≥7.6), and
  Network 11 (new stats engine, UniFi OS Server) are referenced in multiple search snippets but **could not be
  live-fetched from blog.ui.com/community.ui.com to confirm wording — indicative only, not confirmed.**

### (b) API & documentation deltas
- **The Network Integration API v1 path surface is frozen.** Full OpenAPI diff across v10.3.58, v10.4.57, v10.5.67,
  v10.6.102/106/109, and v11.0.97 shows **identical 44 paths, identical verbs, every version.** Zero endpoints added
  or removed since our baseline doc.
- **Device object is still GET+DELETE only** — no PUT/PATCH anywhere, no channel/tx-power/min-rssi/min-rate write
  path at any version. Per-radio writes remain legacy-`rest/device`-only, exactly as documented in `udmcontrol.md`.
- **VPN endpoints remain GET-only** (`/vpn/servers`, `/vpn/site-to-site-tunnels`) through v11.0.97.
- **Site Manager API has published exactly one version, ever** (v1.0.0, 9 paths, all reads except a filtered-read
  `POST /isp-metrics/{type}/query`). No write verb exists anywhere in it.
- **Zero event/alarm/IDS/IPS schemas or paths exist anywhere in the Integration API** — confirmed by grepping all
  380 schemas and 44 paths. Not a bug; there is simply no data model for it.
- **Breaking change in our own dependency, confirmed and actionable now:** `kashalls/external-dns-unifi-webhook`
  was renamed/transferred to **`home-operations/external-dns-unifi-webhook`**, and **v0.11.0 (2026-11-06) dropped
  Integration API support for DNS entirely and requires `UNIFI_SITE` to be the console site NAME, not a UUID.**
  [github.com/home-operations/external-dns-unifi-webhook/releases/tag/0.11.0] We currently pin image
  `ghcr.io/kashalls/external-dns-unifi-webhook:v0.8.2` (`kubernetes/main/apps/network/external-dns-unifi/app/helmrelease.yaml`)
  with `UNIFI_SITE: default` — our site value already happens to be a name, not a UUID, so the config itself would
  survive a bump unchanged. **The real risk is the org rename: Renovate tracks the image path
  `ghcr.io/kashalls/...`, and if that path stops publishing new tags under the old org, Renovate silently stops
  proposing updates** — the exact "Renovate PR gets stuck/parked" failure mode this team has hit twice before
  (`docs/research/renovate-stuck-auto-merge-2026-05.md`, `docs/research/renovate-ha-digest-skip-2026-06.md`).
  **Action for k8s-engineer: verify whether `ghcr.io/kashalls/external-dns-unifi-webhook` still receives tags, and
  if not, repoint the HelmRelease to `ghcr.io/home-operations/external-dns-unifi-webhook` manually** — this is a
  config change, not research, so it is NOT made in this sweep.

### (c) Deprecations/removals
- On Network 11.x, legacy `stat/event`/`stat/alarm`/IDS-IPS collections **"return an error"** per the independent
  Art-of-WiFi UniFi-API-browser tool's README (confirmed working probe against 11.0.89) — same failure mode already
  known, still not restored. [github.com/Art-of-WiFi/UniFi-API-browser/blob/master/README.md]
- USG gateway support reportedly dropped in Network 11 (last supported in 10.6) — **snippet-only, weakly
  corroborated** by a goofball222 changelog-mirror commit note ("standalone network app deprecation by Ubiquiti",
  2026-10-03). Not relevant to us (UDM Pro Max, not a USG).
- `kashalls/external-dns-unifi-webhook` repo renamed to `home-operations/external-dns-unifi-webhook` (see above).

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| `/stat/event`, `/stat/alarm`, IDS/IPS 404 on Network 10.x | **still-blocked** | Zero event/alarm schemas in Integration API v10.4.57→v11.0.97 (self-diffed OpenAPI JSON); Art-of-WiFi README confirms "return an error" on 11.0.89. Alarm Manager webhook (push) remains the only path. |
| Site Manager (cloud) API read-only | **still-blocked** | Only one Site Manager spec version ever published (v1.0.0, 9 read-only paths). developer.ui.com's own "when write endpoints become available" prose could not be re-fetched directly (domain blocked), but the spec mirror shows no write verb has shipped. |
| No typed radio/channel/tx-power write endpoint on Integration API | **partially** | Device object still GET+DELETE only, no write path for any radio field. But `txPowerMode` became *readable* as of 11.0.97 (absent in 10.4.57) — small read-side improvement only. |
| Integration API VPN endpoints read-only | **still-blocked** | `/vpn/servers`, `/vpn/site-to-site-tunnels` GET-only in every version diffed, 10.3.58 through 11.0.97. |
| No API to programmatically create an Alarm Manager rule | **still-blocked** | Zero alarm-related paths/schemas anywhere in the spec at any version checked. |
| 429/rate-limit instability under poller load (no 10.3.x/10.4.x advisory named it) | **could not verify** | Site Manager spec documents 429 as possible on every endpoint; the local Integration API spec documents no rate-limit response codes at all. No 10.5/10.6/11.x release note on polling stability found — community.ui.com (where it would be) is network-blocked in this sweep. |
| Dual-WAN native IPv6 PA (not native on UDM) | **resolved via workaround, not upstream** | Team already implemented ULA+NAT66 to KPN as a workaround (`chg-2026-07-08-002`); the original research doc (`unifi-dualwan-ipv6-pa-2026-07.md`) is no longer present in the repo (superseded by the implemented change, not re-researched this sweep). |

**Honest uncertainty:** developer.ui.com, community.ui.com, blog.ui.com, help.ui.com, and most secondary vendor
sites were DNS-blocked in the research sandbox — an environment limitation, not a paywall. All API-surface claims
above rest on a third-party automated mirror of Ubiquiti's own OpenAPI specs (`opastorello/unifi-api-docs`, sourced
from developer.ui.com's own sitemap/RSC payload), which is strong circumstantial evidence but not a first-party
fetch in this session. Exact current live Network Application version, exact current U7 Pro XGS firmware, and the
429/rate-limit question all need a **kiosk-verify pass**: open developer.ui.com/network/changelog and
community.ui.com/releases directly, and read `/proxy/network/integration/v1/info` on the live console.

---

## 2. Home Assistant

**Deployed:** `ghcr.io/home-operations/home-assistant:2026.11.2` (`kubernetes/main/apps/home-automation/home-assistant/app/helmrelease.yaml`).

### (a) New capabilities
- Latest **stable** is **2026.11.3** (23 Nov 2026). **2026.12.0 is not released yet** — only pre-releases exist
  (2026.12.0b0–b3, through 30 Nov); milestone shows 20 open vs 185 closed items.
  [github.com/home-assistant/core/releases]
- PR #194886, "Add LLM tools to get/set/delete automation configs" (merged 28 Nov, targets 2026.12.0) — new
  LLM-facing automation CRUD tooling, worth tracking if we ever expose LLM control of HA.
- No new core integrations, template-engine additions, or energy-dashboard features found targeted at 2026.12.0.

### (b) API & documentation deltas
- No REST or WebSocket API changes found affecting token-based auth or response shapes in 2026.11.3 or the
  2026.12.0 milestone.
- `rest_command`: 2026.11.3 fix — "no longer logs header values" (secret-hygiene fix only).
- `requires-python` unchanged at `>=3.14.2` between our tag and 2026.12.0b3.

### (c) Deprecations/removals
- Only three breaking-change-labeled items target 2026.12.0, all device-specific (Schlage lock PIN, Overkiz tilt
  covers, Velux tilt positions) — none touch our stack.
- Minor: open issue #195164 — Python 3.14 logs a CRITICAL "SystemExit" message on every restart (cosmetic, but could
  trip a naive log-based health check).

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| `automation.reload` unreliable → our runbook defaults to a full restart after config edits | **not resolved** | No fix found searching `automation.reload`/`script.reload`/`template.reload` issues since 2026-11-01. [github.com/home-assistant/core/issues?q=automation.reload+created%3A%3E2026-11-01] Keep the full-restart default in `hacontrol.md`. |
| Hue v2 API bypass used for powerup/scenes instead of going through HA | **no relevant change** | Only Hue-tagged change since 2026.11.2 is a scene-name validation tweak (PR #193158). No new capability exposure that would change the bypass decision. |
| REST/WebSocket API (long-lived token auth) stability | **no changes found** | Checked 2026.11.3 release notes + 2026.12.0 milestone issue search for `"websocket"` — nothing affecting our auth model. |

**Honest uncertainty:** home-assistant.io, developers.home-assistant.io, and rc.home-assistant.io (the primary
blog/docs/beta-notes sources) all failed DNS in the sandbox; findings are reconstructed from GitHub release/issue
titles only, not full PR bodies or prose docs — re-verify against home-assistant.io once 2026.12.0 actually ships.
Did not check whether the `home-operations/home-assistant` container image (our actual deployed image, a community
rebuild) has published a `2026.12.0` tag yet — separate supply-chain step, out of scope.

---

## 3. Talos Linux + Kubernetes

**Deployed:** Talos **v1.12.6**, Kubernetes **v1.35.3** (`kubernetes/main/talos/talenv.yaml`) — unchanged since the
prior June 2026 research doc recommended upgrading to v1.13.4. **That recommendation was never executed.**

### (a) New capabilities
- **Talos 1.14.0** (GA): workload isolation via new `sandboxd` (opt-in, new clusters only by default — upgrading
  alone changes nothing on existing clusters); native BGP via embedded GoBGP; DNS-over-TLS/HTTPS per resolver;
  declarative veth; LVM volume/VG provisioning; RAID1 MD arrays; dedicated ETCD/CRI/KUBELET/LOG partitions; periodic
  fs trim; XFS online scrub; ICMP redirects off by default; etcd+kube-apiserver now TLS 1.3 minimum; support bundles
  age-encrypted by default. [github.com/siderolabs/talos/releases/tag/v1.14.0]

### (b) API & documentation deltas
- **Latest stable Talos: v1.14.7** (2026-11-24). Latest 1.13.x patch: v1.13.13 (2026-11-26, courtesy tail).
  1.15.0 is beta-only, not GA. [github.com/siderolabs/talos/releases]
- **etcd metrics/health endpoint moved from :2379 to :2383 in 1.14.0** — update any firewall rule or scrape config
  that targets 2379 before/during a 1.14 hop.
- Docs site restructured (`siderolabs/docs` moved from `website/content/v1.X/...` to `public/talos/v1.X/...`); old
  raw-mdx URLs from the June doc now 404 — use the new path.
- Image Factory URL scheme unchanged (`factory.talos.dev/metal-installer/<schematic-id>:<version>`);
  `ghcr.io/siderolabs/installer` is no longer published at all as of 1.14 (Factory-only now). Our two extensions
  (`drm/i915`, `firmware/intel-ucode`) both still exist on the `release-1.14` extensions branch.
- Kubernetes latest stable: **v1.37.3** (2026-11-25); v1.36.7 and v1.35.11 released the same day.
  [github.com/kubernetes/kubernetes/releases]

### (c) Deprecations/removals
- Talos 1.14.0 breaking: `talosctl apply-config --mode=reboot` removed; custom TLS cipher-suite settings ignored
  under TLS1.3; in-tree iSCSI volume plugin stops working *if* workload isolation is enabled (we'd need a CSI
  driver — Rook-Ceph already provides one, low risk).
- Kubernetes 1.37.0: `scheduling.k8s.io/v1alpha2` dropped (we don't use it — Cilium/Rook-Ceph/Envoy
  Gateway/cert-manager/external-dns/VolSync don't touch this API). kube-proxy default mode shift iptables→nftables
  is N/A (we run no kube-proxy).

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| Talos 1.12.6 is EOL / past community support — still not upgraded | **Still true, and now worse: two minors behind, with a now-patched low-severity CVE unaddressed.** 1.13 is *also* now past its own EoCS window (ended at the 1.14.0 release); 1.12.6 lacks the fix for **CVE-2026-77564** (support-bundle leaks registry credentials in plaintext, CVSS 3.1 Low, fixed in 1.12.9/1.13.3). | Support matrices for v1.13/v1.14 (raw.githubusercontent.com/siderolabs/docs); CVE: github.com/siderolabs/talos/security/advisories/GHSA-7cxh-94cf-mfp6; last 1.12 tail patch github.com/siderolabs/talos/releases/tag/v1.12.11 |
| Recommended next hop (June doc said 1.13.4) | **Superseded.** Current latest stable is 1.14.7; the path is still no-skip-minors, i.e. 1.12.6→1.13.x (latest patch)→1.14.7, two hops, not a direct jump. | github.com/siderolabs/talos/releases |
| Kubernetes 1.35.3 support window | **Not yet EOL** (still in the latest-3-supported-minors window, patched 2026-11-25 same day as 1.36/1.37) but it's the oldest of the three, and 1.38 is already in beta — will age out once 1.38 GAs. Next hop: at least 1.36, ideally 1.37 (both in Talos 1.14's supported range 1.33–1.37). | github.com/kubernetes/kubernetes/releases |

**Honest uncertainty:** docs.siderolabs.com, kubernetes.io, and endoflife.date were not resolvable in the sandbox;
every fact above was cross-verified via the raw GitHub docs mirror or GitHub releases/advisories directly instead.
The Kubernetes 1.36/1.37 CHANGELOG files are large; only the deprecation/urgent-upgrade-notes front matter was read
in full, not every SIG-level entry — a buried breaking change is possible but unlikely given nothing in our stack
touches scheduling extensions or SELinux.

---

## 4. Flux v2 (flux-operator / flux-instance)

**Deployed:** flux-operator and flux-instance charts both **v0.62.1**
(`kubernetes/main/bootstrap/helmfile.d/01-apps.yaml`); Flux **distribution pinned to `"2.9.x"`**
(`kubernetes/main/apps/flux-system/flux-instance/app/helmrelease.yaml`), with an inline comment noting the same
0.62.1 artifact already ships 2.10.0 as an available distribution — we're deliberately one minor behind on purpose
("one minor per step", `chg-2026-11-20-080`).

### (a) New capabilities
- **flux-operator v0.64.0** (26 Nov 2026, latest): MCP server now serves "Flux agent skills"; fixed storage-migration
  listing through cache; fixed node-condition polarity in the web UI dashboard.
- **v0.63.0**: watch-config selector settable via env var; new ArtifactGenerator namespace management;
  `ExternalArtifact.status.exportedInputs` propagated to ResourceSetInputProvider.
- **Flux distribution 2.10.0** (26 Oct 2026): object identity GA (feature gate retired); SPIFFE mTLS between
  controllers; Notification `Event`/`Alert`/`Provider` APIs promoted to v1; OCIRepository listed as a chart source
  for HelmRelease (new capability per the 2.10.0 highlights — worth testing before relying on it); Kustomization
  gains SOPS decryption for comment-regex-encrypted files; ImageUpdateAutomation gains `policyChangeDelay` and
  push-retry; new Zoom/incident.io/Mastodon notification providers.
- **Flux 2.10.1** (20 Nov 2026) is a pure bugfix release for 2.10.0's new machinery: credential-cache key fixes,
  lazy decryption-SA resolution, ORAS bumped to restore registry auth, git symlink fix. No 2.11.x/2.12.x exists yet.

### (b) API & documentation deltas
- Bundled component versions in Flux 2.10.0: source-controller v1.10.1, kustomize-controller v1.10.1,
  helm-controller v1.7.1, notification-controller v1.10.0, image-automation-controller v1.3.0.
- Could not reach `fluxoperator.dev` or `fluxcd.control-plane.io` (DNS-blocked) — the flux-operator chart↔distribution
  compatibility matrix is unverified beyond our own repo comment.

### (c) Deprecations/removals
- **2.10.0 breaking:** default RBAC no longer grants `create` on `serviceaccounts/token` (object identity always-on)
  — **a ClusterRole must be bound to controller ServiceAccounts before upgrading**, or token-identity workloads fail.
- **2.10.0:** converting v1beta3 `Alert`/`Provider` → v1 drops `Alert.spec.summary` (→ `eventMetadata.summary`) and
  `Provider.spec.interval`; Azure Event Hub static JWT/TLS/proxy settings in `secretRef` dropped (use
  `proxySecretRef`/`certSecretRef`).
- `.spec.kubeConfig.configMapRef` legacy `audiences` key replaced by a `credential.auth.fluxcd.io/audiences`
  annotation.
- **Security — relevant to our CURRENT pin, not just the upgrade target:** GHSA-mwcp-qpcg-fr7c (CVSS 7.1 High,
  published 11 Aug 2026) — the flux2-installed `allow-webhooks` NetworkPolicy lets any pod in the cluster reach
  notification-controller's event server unrestricted by port, enabling DoS and forged alerts/commit-statuses/PR
  comments. **Affected: flux2 < v2.9.3. Fixed: v2.9.4.** We pin the range `"2.9.x"`, not an exact patch — **verify
  which exact 2.9.x patch is actually resolved/running is ≥2.9.4.**
  [github.com/fluxcd/flux2/security/advisories/GHSA-mwcp-qpcg-fr7c]

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| Pinned to Flux distribution 2.9.x despite 2.10.0+ already in the bundled artifact — safe/worthwhile to move now? | **Caution still warranted, not urgent.** 2.10.0 shipped a real RBAC breaking change plus enough regressions that 2.10.1 (3 weeks later) was a pure bugfix release touching credentials, decryption, and OCI auth — exactly the surfaces we rely on. Move to 2.10.x only after (1) pre-binding the ClusterRole for `serviceaccounts/token`, (2) confirming no `Alert`/`Provider` objects use the dropped v1beta3 fields, (3) targeting 2.10.1+, not 2.10.0. | github.com/fluxcd/flux2/releases/tag/v2.10.0, .../tag/v2.10.1 |
| Exact running 2.9.x patch vs. the Aug-2026 NetworkPolicy CVE (fixed 2.9.4) | **unverified — needs a live check**, not resolved by this sweep (no cluster access). | github.com/fluxcd/flux2/security/advisories/GHSA-mwcp-qpcg-fr7c |

**Honest uncertainty:** could not verify flux-operator's own chart↔distribution compatibility table (both docs
domains DNS-blocked). Could not confirm whether "OCIRepository as a HelmRelease chart source" in 2.10.0 is genuinely
new or an extension of existing `chartRef` support — release notes list it as a feature with no migration detail.
No CVE found for source-controller/kustomize-controller/helm-controller since our version — only the
notification-controller NetworkPolicy issue above.

---

## 5. Cilium

**Deployed:** chart/image **1.19.8** (`oci://quay.io/cilium/charts/cilium`,
`kubernetes/main/apps/kube-system/cilium/app/`). Full kube-proxy replacement, L2 announcements for bare-metal
LoadBalancer IPs, no BGP. A `timeout: 15m` override exists because the 5-minute Helm default once triggered a bad
mid-roll rollback across the 6-node agent DaemonSet.

### (a) New capabilities since 1.19.8
- **1.20.0** (29 Jul 2026): Gateway API bumped 1.4→1.6.1 (ListenerSets, BackendTLSPolicy, TCPRoute/UDPRoute,
  ExternalAuth filter, native CORS, 303/307/308 redirects) — only actionable if we ever switch from Envoy Gateway
  to Cilium's own Gateway controller (`envoy.enabled: false` today, not actionable now).
- BGP Control Plane moved to GoBGP v4.6.1 with new route-policy inspection commands — **no documentation
  recommends BGP over L2 announcements for home/bare-metal networks**; L2 doc still frames L2 as the intended choice
  absent BGP-capable routing. No reason to switch.
- Hubble: policy-attribution for audit verdicts, a config-drift metric exposing un-applied ConfigMap settings
  (useful signal for "does this agent need a restart").
- Service LB: Maglev now honors `service.cilium.io/weight` on EndpointSlices (0 = drain).
- 1.19 patch line (1.19.9→1.19.11): mostly dependency/security bumps; nothing L2/kube-proxy-replacement-specific.

### (b) API & documentation deltas
- Default CNI config version moves 0.3.1→1.0.0 in 1.20.0 (N/A — chart manages ours).
- `upgradeCompatibility` Helm value should be set to the cluster's original install version to minimize datapath
  disruption during a minor jump — **not currently set in our HelmRelease; worth adding before any 1.19→1.20 hop.**
- Official guidance: upgrade to the latest patch of the current minor before crossing a minor boundary — implied
  safe path for us is **1.19.8 → 1.19.11 → 1.20.5**, not a direct jump.
- L2 announcements doc unchanged in substance: still Beta, single-node-answers-all, incompatible with
  `externalTrafficPolicy: Local`, no shared-IP support — matches our config, no new constraint.

### (c) Deprecations/removals (1.19.8 → 1.20.0)
None apply to our deployment, confirmed against our actual HelmRelease values: legacy Mutual Authentication (not
used), Envoy Go extensions (not used), Kafka-aware policies (not used), `CiliumNodeConfig` v2alpha1 (not used),
libnetwork integration (not used), custom CNI configuration (default version bump only, no custom config of ours).

### CVE review
Ten advisories reviewed individually against our version; **only one is relevant**: **CVE-2026-111943** (Go
toolchain trusts a compromised eMudhra CA) — fixed via a Go bump in Cilium **1.19.10**. No other CVE after 1.19.8
touches kube-proxy-replacement or L2 announcements specifically.
[github.com/cilium/cilium/security/advisories, github.com/cilium/cilium/releases/tag/v1.19.10]

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| 15-min HelmRelease timeout + `maxUnavailable: 1` needed because the 5-min default triggered a bad mid-roll rollback on the 6-node agent DaemonSet | **Not resolved** — no fix found in 1.19.9 through 1.20.5 release notes; no chart or agent change alters rollout speed, readiness-gate timing, or DaemonSet update ergonomics. Keep the current workaround through any upgrade. | github.com/cilium/cilium/releases/tag/v1.19.9 through v1.20.5 (all checked); confirmed against our live HelmRelease values |

**Recommended upgrade path (not executed — research only):** 1.19.8 → 1.19.11 (latest 1.19 patch, picks up the Go
CA-trust fix, zero breaking changes) → then separately 1.19.11 → 1.20.5, setting `upgradeCompatibility: "1.19"` for
that second step. Canary/drain-test before full rollout per our own rollout rules either way.

**Honest uncertainty:** docs.cilium.io itself was unreachable (DNS-blocked); all doc claims came from the raw GitHub
mirror of `main`, not the published/stable-branch rendering. Did not individually review 1.20.1–1.20.4 release notes
(only 1.20.0 and 1.20.5 in full) — 1.20.5's summary line mentions an unspecified "L2 announcements" control-plane
bugfix without detail that wasn't drilled into. Did not check advisory-list pages 2–5 beyond page 1 of 10 visible
entries. No source confirmed a hard "cannot skip minors" rule for Cilium (unlike Talos) — only a *recommendation*.

---

## 6. Rook-Ceph

**Deployed:** `rook-ceph-operator` and `rook-ceph-cluster` charts both **v1.21.2**; Ceph image explicitly pinned to
`quay.io/ceph/ceph:v19.2.1` ("Squid") via `cephImage.repository/tag`, deliberately overriding the chart's own
v1.20+ default of Ceph "Tentacle" (v20), per an inline comment in
`kubernetes/main/apps/rook-ceph/rook-ceph-cluster/app/helmrelease.yaml`.

### (a) New capabilities
- Latest chart is **v1.21.3** (2026-11-24, patch-only; no v1.22 exists yet). New since 1.21.2: `mapOptions`/
  `unmapOptions` for EC-pool storage classes; OSD updates restrictable to one failure domain at a time; RGW
  auto-creates a system user for zones with custom endpoints; object-pool placements allow up to 32 storage
  classes; realm/zonegroup deletion now finalizer-blocked; several security-hardening fixes (mon secret kept out
  of cleanup-job spec, account-purge args no longer shell-interpolated, OSD UUID/mode validated before deploy).
  None breaking — a routine chart bump. [github.com/rook/rook/releases/tag/v1.21.3]
- Chart's default Ceph image is now **`quay.io/ceph/ceph:v20.2.4`** (Tentacle). Tentacle went GA with 20.2.0 in Nov
  2025 and has shipped 20.2.1/20.2.3/20.2.4 (Aug 2026, CVE hotfix). No v21 ("Umbrella") exists yet.
  [raw.githubusercontent.com/rook/rook/v1.21.3/deploy/charts/rook-ceph-cluster/values.yaml]

### (b) API & documentation deltas
- v1.21.0 made **msgrv2 required by default** (needs 5.11+ kernel) — if not already set, confirm
  `network.connections.requireMsgr2` matches our intent under `cephClusterSpec`.
- v1.21.0: Rook **no longer sets default CSI image tags** — defaults now come from ceph-csi-operator itself; check
  our `csi-drivers-helmrelease.yaml` overrides still take effect after any future bump.
- **Correction to our own repo comment:** could NOT confirm that CephFS `ms_mode` moved into `CephCluster.spec.csi`.
  Current upstream docs still show it set via the operator env var `CSI_CEPHFS_KERNEL_MOUNT_OPTIONS=ms_mode=secure`,
  not a CR field — **worth re-checking the actual live manifest rather than trusting the in-repo comment.**
  [raw.githubusercontent.com/rook/rook/master/Documentation/CRDs/Cluster/ceph-cluster-crd.md]

### (c) Deprecations/removals
- v1.21.0: Helm OCI chart tags dropped the `v` prefix (`1.21.0`, not `v1.21.0`) — affects any pull-by-tag tooling.
- v1.21.0: new NFS installs must define their own `.nfs` CephBlockPool (existing clusters unaffected).

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| Pinned to Ceph Squid v19.2.1 instead of chart-default Tentacle v20 | **The pin is now stale and risky on security grounds, independent of Tentacle's maturity.** Squid's own EOL is **December 2026 — this month** (Tentacle EOL is June 2027). v19.2.1 is in the affected range of at least four confirmed High-severity GHSAs, all fixed by 19.2.6/20.2.4: CVE-2025-52555, CVE-2025-30156, CVE-2026-54330, CVE-2026-39944, CVE-2026-50152. **Recommendation: bump the pin to v19.2.6 now at minimum; treat the Squid→Tentacle move as a near-term, not indefinitely-deferred, project.** | EOL table: raw.githubusercontent.com/ceph/ceph/main/doc/start/os-recommendations.rst; CVEs: github.com/ceph/ceph/security/advisories/GHSA-{89hm-qq33-2fjm,7q3q-3975-qw3q,rmjq-ffrm-j6vj,j73r-qrgx-jvq2,rg9p-5xcp-wm8h} |
| Hand-filtered copy of chart PrometheusRules (chart's rules aren't job/node-scoped, so the chart's own `createPrometheusRules` is kept disabled and we ship our own filtered copy) | **Not fixed upstream.** Neither the monitoring doc nor the CephCluster CRD doc expose a node/job filter for `createPrometheusRules`. Keep maintaining our own filtered copy. | raw.githubusercontent.com/rook/rook/master/Documentation/Storage-Configuration/Monitoring/ceph-monitoring.md |

**Honest uncertainty:** ceph.io, docs.ceph.io, and endoflife.date all failed DNS in the sandbox; EOL dates and CVE
ranges above came from the `ceph/ceph` GitHub repo directly (raw docs + Security Advisories), treated as equally
primary. A community report that `allow_ec_optimizations` crashes OSDs on Tentacle 20.2.0 is WebSearch-snippet-only
and unconfirmed against a primary changelog — flag as "reported, unverified." CVE-2024-47866 (RGW DoS) shows
"Patched versions: None" on its own GHSA page despite downstream distro trackers listing fixes — unclear if upstream
ever shipped a dedicated fix; needs follow-up. Did not independently verify exactly which Rook version moved
CephFS `ms_mode` (only current `master` docs checked).

---

## 7. Prometheus / Loki / Grafana (observability stack)

**Deployed:** kube-prometheus-stack chart **78.5.0** (appVersion v0.86.1); prometheus-operator-crds chart
**27.0.1** (appVersion v0.89.0, standalone, `crds: Skip` on the main chart); Loki chart **6.55.0** (app 3.6.7);
Grafana standalone chart **10.5.15** (app 12.3.1).

### (a) New capabilities
- **kube-prometheus-stack** latest is **94.3.0** (appVersion v0.95.2, 30 Nov 2026). Default Prometheus image moved
  v3.7.2 → v3.16.0-distroless; default Alertmanager v0.28.1 → v0.35.1. Prometheus 3.16.0 adds an experimental
  `integral()` PromQL function; 3.15.0 improved native-histogram chunk encoding and stopped aborting a whole OTLP
  payload when one metric has no datapoints.
- **prometheus-operator-crds** latest is **33.0.2** (appVersion v0.95.2 — exact match for kube-prometheus-stack
  94.3.0's operator).
- **Loki** latest stable is chart **21.6.4** / app **3.7.11** (27 Nov 2026); a 4.0.0-rc.x train (not stable yet)
  adds a `multi_tenant` LogQL stats label and new S3 storage-class support.
- **Grafana** latest standalone chart is **14.7.0** / app **13.3.2** (24 Nov 2026) — notably the exact Grafana
  subchart version kube-prometheus-stack 94.3.0 now depends on, so bumping both together keeps embedded and
  standalone Grafana in sync.

### (b) API & documentation deltas
- **Chart repo migration with a deadline:** both the Loki and Grafana standalone charts have moved out of
  `grafana/helm-charts`. Loki's chart source now lives in `grafana/loki`; the OSS Helm *packaging* repo is now
  **`grafana-community/helm-charts`**, forked at chart 6.55.0 — exactly our pin. `grafana/helm-charts` now only
  maintains Loki for Enterprise customers, with support for the old repo **ending 2026-01-30** per its own README
  (note: that date reads as already-past relative to today, 2026-12-01 — likely a typo for 2027-01-30 in the
  upstream README; **verify the exact year directly before treating the deadline as firm**). **Action needed
  regardless: repoint our HelmRelease `sourceRef`/chart repo URL to `grafana-community/helm-charts` before that
  deadline, whenever it precisely falls.**
  [raw.githubusercontent.com/grafana-community/helm-charts/main/charts/{loki,grafana}/README.md]
- Loki's `schemaConfig` is empty by default in both our pin and latest — **no forced schema migration from a
  straight chart bump**; whatever `schema_config` we've hand-set stays authoritative.
- kube-prometheus-stack **90.x**: control-plane ServiceMonitors drop file-based TLS/token credentials for a
  Secret + `authorization`/`tlsConfig` block design — the one true values.yaml-shape break between our pin and
  latest. **85.x**: distroless becomes the default image variant for `prometheus`/`prometheus-node-exporter`
  (relevant if we mirror images). **92.x**: workloads default to `nodeSelector: {kubernetes.io/os: linux}`
  (harmless, all-Linux nodes).

### (c) Deprecations/removals
- **79.x**: default Grafana admin password `prom-operator` removed; random password in a Secret now.
- **94.x**: `automountServiceAccountToken` defaults to `false` for Alertmanager/Thanos Ruler/admission-webhook SAs.
- **93.x**: operator ClusterRole adds `alertmanagerconfigs/status`, drops `delete` on core `pods`. **91.x**:
  operator ClusterRole drops wildcard verbs.
- Full per-version breaking-change list: `github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/UPGRADE.md`
  (sections 79.x–94.x).

### CVEs since our pins
- **Alertmanager — High, CVSS 7.6, GHSA-w5g2-x24w-p3fq** (published 2026-10-29): Alertmanager API v2 accepts
  cross-origin requests, letting any site a user opens read alerts or create alerts/silences on an unauthenticated
  instance. Affects `>=0.17.0`; fixed in **0.34.2**. **Our pinned chart (78.5.0) ships Alertmanager v0.28.1 —
  affected.** Latest chart (94.3.0) ships v0.35.1 — fixed.
  [github.com/prometheus/alertmanager/security/advisories/GHSA-w5g2-x24w-p3fq]
- **Grafana**: v13.3.2 and v12.4.16 (both 24 Nov 2026) fix CVE-2026-107561, CVE-2026-88960, CVE-2026-88943. No
  12.3.x security release appears in the recent release list — **the 12.3 branch we run (12.3.1) appears to no
  longer get security backports; the only patch path is moving to 12.4.x+ or 13.x.**
- No published advisories found for Loki or prometheus-operator itself.

### Known-limitation resolution check

| Limitation | Status | Evidence + source |
|---|---|---|
| Is pinned `prometheus-operator-crds 27.0.1` (appVersion v0.89.0) still compatible with pinned `kube-prometheus-stack 78.5.0` (appVersion v0.86.1) today? | **Yes, compatible today** — the CRD chart's app version is newer than the operator we run; CRD schema changes in this family are additive. | Chart.yaml for both charts at their pinned versions, raw.githubusercontent.com |
| Would a straight bump of kube-prometheus-stack to latest (94.3.0) work without also bumping the CRD chart? | **No — would break.** UPGRADE.md requires CRDs applied first at five operator-version boundaries between our CRD floor (v0.89.0) and 94.3.0's operator (v0.95.1/.2). **The CRD chart that resolves it is `prometheus-operator-crds 33.0.2`** — bump both charts together in the same change. | github.com/prometheus-community/helm-charts/blob/main/charts/kube-prometheus-stack/UPGRADE.md |

**Honest uncertainty:** `api.github.com` and `artifacthub.io` were not resolvable in the sandbox; dates/versions
above came from scraped release-page HTML, not the GitHub API or Helm chart index timestamps, so some
version-history gaps are possible. Whether our in-repo Loki `schema_config` is already on TSDB/schema v13 is a
repo-content question not checked this sweep (external-research-only task). The Grafana CVE detail (CVSS/affected
component) wasn't opened per-advisory except for the one Alertmanager GHSA — time-boxed. The chart-repo-migration
deadline date (2026-01-30 in the fetched README) is almost certainly a typo for 2027 given today's date, but this
was not independently resolved — **verify the real year before treating it as urgent.**

---

## Sources

Every live source URL is cited inline in its component section above, each paired with the version it applies to.
No URL in this report was guessed; every fetch that failed (DNS-blocked vendor domain, JS-rendered shell) is called
out as "could not verify" in that section's Honest Uncertainty, per the sweep's standing rule.

— Atlas
