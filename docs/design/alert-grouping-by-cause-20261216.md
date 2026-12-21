# Alert grouping by cause (wq-390, 2026-12-16, Sibyl)

**Problem.** Alertmanager groups on `[alertname, severity]` and the card receiver makes one card per
alert labelset. One root cause (a node down, Ceph degraded, Flux down, an AP gone) shows up as many
notifications and many cards.

**Story.** One root cause gives one notification and one card, and the card lists its symptoms.

## Labels

Every alert gets two labels: `cause` (a short fixed list) and `cause_scope` (what splits one cause into
separate incidents).

| cause | Source of the label | cause_scope |
|---|---|---|
| `node` | kps groups node-exporter, node-network; relabel `KubeNode*`/`Kubelet*` | empty (6 nodes; a multi-node fault usually has one cause) |
| `control-plane` | kps etcd, apiserver-slos, controller-manager, scheduler; relabel other `Kube*` system alerts | empty |
| `storage` | kps kubernetes-storage; relabel `type=ceph_default` (rook chart), `component=ceph-osd` | empty |
| `flux` | relabel `component=flux-gitops` | empty |
| `network` | relabel `component=unifi-*|cilium|blackbox-exporter|headscale`; Loki unifi/headscale rules | `hostname` (the AP) |
| `secrets` | relabel `ExternalSecretSyncError` | empty (one 1Password Connect) |
| `monitoring` | kps alertmanager, prometheus, operator, config-reloaders, kube-state-metrics, general | empty |
| `ha` | relabel `HAConfigEntry*`, `component=afvalkalender|presence-guard|ha-zones` | empty |
| `zigbee-coordinator` | already on the Loki zigbee2mqtt rules (wq-393); relabel `ZigbeeCoordinatorTcpDown` | empty |
| `host` | relabel `component=aiops-hosts`, `target_friendly` = one of the Macs | `host` / `target_friendly` |
| `hygiene` | relabel `component=aiops-certs|tokens|renovate` | empty |
| `app` | kps kubernetes-apps, kubernetes-resources; own rules with any other `component`; CNPG, KubeJobFailed, CronJobNoRecentSuccess | `namespace` |
| `admission` | own rule `AdmissionPolicyDenialLoop` (sets both labels itself) | `policy` |
| `unclassified` | fallback for anything left | `alertname` (same as today) |

Where the labels come from:

- **Upstream kps rules:** `defaultRules.additionalRuleGroupLabels`, only on groups that have alerting rules
  and no recording rules. In the rendered chart 124 alerting rules gain `cause`, and 0 recording rules
  change.
- **Everything else:** Prometheus `additionalAlertRelabelConfigs` (20 rules, first match wins, a rule never
  overwrites a `cause` that is already set). This keeps the rook chart rules and our 25 PrometheusRule
  files unedited. The relabeling only changes the alerts that are sent out, so `ALERTS` keeps its labels
  for these rules.
- **Loki ruler alerts:** these do not pass through Prometheus. Their 7 rules without a cause now set it
  in `loki-rules.yaml`.

## Alertmanager

- **Root grouping:** `group_by: [cause, cause_scope]`, `group_wait: 60s` (a cascade lands in the first
  notification), `group_interval: 10m` (follow-ups are batched), `repeat_interval` stays 24h.
- **`ha-critical`:** keeps `[alertname, severity]`, so the HA webhook payload does not change.
- **Unchanged:** the severity/receiver routes and the time intervals.
- **Inhibit rules** (the source alert stays visible; muted symptoms that still fire after the source
  resolves are notified then):
  1. `KubeNodeNotReady|KubeNodeUnreachable|KubeletDown` mute `cause=app|storage` warning/info across the
     whole cluster. Pod alerts carry no `node` label, so this rule has no `equal`. It never mutes
     namespace `observability` or `cause=monitoring` (the alert pipeline must stay visible), and never
     `KubePersistentVolume(Inodes)FillingUp`.
  2. `CephHealthError` mutes the other `cause=storage` warning/info alerts, except PVC filling up. It also
     mutes the app workload symptoms (`KubePod*`, `KubeStatefulSet*`, `KubeDeployment*`, `KubeJobFailed`)
     outside namespace `observability`.
  3. `FluxKustomizeControllerDown` mutes `FluxKustomizationsNotReady`.
  4. `UnifiApOffline` with a non-empty `hostname` mutes the other `cause=network` warning/info alerts on
     the same `hostname`. Its `absent()` variant has no hostname, so it mutes nothing.

These conditions come from the Argus review (chg-2026-12-16-009).

## Expected effect (real `ALERTS`, last 7 days, Watchdog/InfoInhibitor excluded)

| | Today | With cause grouping |
|---|---|---|
| Alertmanager groups (alertname+severity → cause+scope), all routes | 19 groups, 131 group episodes | 20 groups, 108 episodes |
| Cards (non-critical, null routes excluded) | 30 distinct labelsets = 30 cards | **16 group keys = 16 cards (−47%)** |

The biggest merges: `network` 11 series → 5 (one per AP plus the gateway), `control-plane` 3 → 1 (etcd
fragmentation on the 3 control-plane nodes), `ha` 3 → 1, `secrets` 2 → 1, `hygiene` 3 → 1.

No node, Ceph-error or Flux-down event fired in this window, so inhibit rules 1–3 are not in these
numbers. Grouping does not fix flapping: `UnifiRadioNoChannel` alone has 72 episodes. That needs
`keep_firing_for` on the rule (follow-up).

## Card side (for Mack's team): one card per group key

- **Upsert key:** the receiver name plus the sorted `groupLabels` (`cause`, `cause_scope`) from the
  webhook payload. Do not use the raw `groupKey`, because it includes the route path and changes when the
  route tree changes.
- **Card content:**
  - Title: `<cause>[/<cause_scope>]: <n> alert(s)`, with `commonLabels.alertname` when there is only one.
  - Body: a table from `alerts[]`. Each row has the alertname, the key labels (namespace, hostname,
    instance), `startsAt`, and the alert's own status.
- **Updates:**
  - Each notification for the same key updates the table.
  - A new fingerprint adds one Updates line ("+ KubePodNotReady ns=x").
  - A resolved alert adds one line.
  - Payload `status=resolved` (all alerts resolved) closes the card.
  - If the same key fires again within 24 h, the receiver reopens that card instead of making a new one.
    This also contains flapping.
- **No sound and no critical:** the card receiver still skips critical alerts.
- **Rollout:**
  - Alerts now carry two extra labels. Until the receiver changes, its per-labelset key will see each
    currently firing alert as new once. Strip `cause` and `cause_scope` from the per-alert key, or accept
    one round of duplicate cards.
  - Changing `group_by` also re-notifies the open groups once on every receiver.
- **Wording:** the ntfy title template falls back to the word `grouped` when one notification holds
  several alertnames. Showing `groupLabels.cause` there is a small template follow-up.
