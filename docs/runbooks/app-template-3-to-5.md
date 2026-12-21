# Runbook: bjw-s app-template 3.7.3 to 5.4.0 (the other 33 apps)

Source: tsk-2026-12-21-120, PR 134 (it-tools, the first app). Everything below comes from reading the public chart
source, not from a render on the cluster: `bjw-s-labs/helm-charts`, tags `app-template-5.4.0` (v5) and
`app-template-3.7.3` (v3). Paths are under `charts/library/common/templates/` unless stated. Line numbers are of
those tags. Nothing here was rendered or run; the render diff in CI is the check per app.

## What changes between 3.7.3 and 5.4.0

| Topic | v3.7.3 | v5.4.0 | Effect on us |
|---|---|---|---|
| Pod selector label | `app.kubernetes.io/component` (`classes/_deployment.tpl:10,60`) | `app.kubernetes.io/controller`, value is the controller identifier (`lib/controller/metadata/_selectorLabels.tpl:9-14`) | A Deployment or StatefulSet selector is immutable, so the workload must get a new name. Any policy that selects on `component` stops matching. |
| Service selector | name, instance, `component` (`classes/_service.tpl:115-121`) | name, instance, `controller` = identifier (`classes/_service.tpl:128-134`) | Follows the new label by itself. Handwritten Services that select on `component` break. |
| Controller name | fullname, plus `-<id>` only with more than one controller (`lib/controller/_valuesToObject.tpl:8-22`, v3) | `lib/common/_determineResourceNameFromValues.tpl:10-40`: fullname, `-<id>` with more than one item, then `suffix` (lines 33-38) or `forceRename` (12-13) | `suffix` gives the new Deployment name. The `controller` label stays the identifier, not the suffixed name. |
| Service name | fullname, `-<id>` only for a non-`primary` service when there are more than one (`lib/service/_valuesToObject.tpl:10-20`, v3) | same function as above, `primary` no longer counts: with more than one Service every one gets `-<id>` | Apps with two Services: the formerly primary one is renamed (checked: `primary` is not read anywhere in the v5 naming code, `service/_enabled_services.tpl:23` passes `itemCount`). Keep it with `forceRename`. |
| PVC name | fullname plus `-<id>` always (`lib/pvc/_valuesToObject.tpl:10-20`, v3) | same function: `-<id>` only with more than one chart-made PVC (`lib/pvc/_getByIdentifier.tpl:11`, `lib/pvc/_enabled_pvcs.tpl:16`) | **A single chart-made PVC loses its `-<id>` and becomes a new, empty claim** (read: v5 `_determineResourceNameFromValues.tpl:22-31`, itemCount is 1; v3 `lib/pvc/_valuesToObject.tpl:17-19` always appended it unless the release name equals the identifier, in which case nothing changes). Keep the old name with `forceRename`: it wins over prefix, suffix and id (lines 12-13) and the pod volume takes the same name (`lib/pod/fields/_volumes.tpl:49-52`). Checked in the chart source; `global.alwaysAppendIdentifierToResourceName: true` would also keep the name but changes every resource of the release, so it is not used. |
| ConfigMap and Secret name | fullname plus `-<id>` | `-<id>` only with more than one chart-made ConfigMap | **A single chart-made ConfigMap loses its `-<id>`**; a `persistence` item that names it then waits in `ContainerCreating` (seen live 2026-12-21, music-assistant-pqc-proxy). Hits `esphome-pqc-proxy` and `network-ups-tools` (the only two others with `configMaps:`, grep). Point `name` at the new name in the same commit. |
| `nameOverride` per object | supported | gone, replaced by `prefix`, `suffix`, `forceRename` (`docs/.../upgrades/3-to-4.md:8-16`) | None of the 33 uses it (measured, grep). |
| Release/fullname | `global.nameOverride` = release name (`app-template/templates/common.yaml:5-9`), fullname = release name (`lib/chart/_names.tpl:14-30`) | identical | Release `it-tools` gives Service, HTTPRoute `it-tools`. |
| Service account | none unless configured; pod uses `default` | a SA named after the release is created and used when no `serviceAccount` is set (`values/_init.tpl:62-85`, `lib/pod/fields/_serviceAccountName.tpl:11-16`) | New object per app. The v3 syntax `serviceAccount: {create, name}` is read as two SA identifiers and must be rewritten. |
| ServiceMonitor `jobLabel` | the ServiceMonitor name (`classes/_serviceMonitor.tpl`), normally not a label on the Service, so Prometheus uses the Service name as `job` | `app.kubernetes.io/name` unless `jobLabel` is set (`lib/servicemonitor/fields/`), so `job` is the release name | No change where the Service is named after the release. **`headscale` changes**: `job` goes from `headscale-metrics` to `headscale`. To keep the old value set `jobLabel: app.kubernetes.io/service` on that ServiceMonitor. |
| Route `backendRefs.name` | first tried as a Service identifier, then used literally (`classes/_route.tpl`) | used literally; an identifier goes in `backendRefs.identifier` | None of the 32 remaining apps puts an identifier in `name` (measured in the values, 2026-12-21). |
| Token automount | `true` (`lib/pod/_spec.tpl:11`, v3) | `false` (`lib/pod/_spec.tpl:11`, v5) | Apps that call the Kubernetes API need `defaultPodOptions.automountServiceAccountToken: true`. |
| Deployment strategy default | `Recreate` (`lib/deployment/_valuesToObject.tpl:9`) | same line, same value | Unchanged. |
| Probes, container securityContext, `enableServiceLinks` | probes off unless `enabled` (`lib/container/fields/_probes.tpl:13-18`), securityContext only when set (`lib/container/_spec.tpl:24-25`), links false | identical lines | Unchanged (diff of both files shows no change). |
| StatefulSet `serviceName` | fullname (`classes/_statefulset.tpl:50`, v3) | fullname unless set (`classes/_statefulset.tpl:60-68`) | Unchanged by default. |
| NetworkPolicy chart objects | `component` selector (`classes/_networkpolicy.tpl:23`, v3) | `controller` selector (`classes/_networkpolicy.tpl:17-32`) | None of the 33 uses chart networkpolicies (measured, grep). Our own Cilium policies are separate files and use `component`. |

Answer for PR 134 (it-tools), derived from the lines above:

- Service: single Service, release `it-tools`, so the name stays `it-tools` (`_determineResourceNameFromValues.tpl:22-31`
  is skipped for one item; `_service.tpl:24`). HTTPRoute backend `name: it-tools` (`classes/_route.tpl:100-101`) keeps
  matching.
- Selector: `controller: it-tools`, resolved from the identifier (`_service.tpl:128`, `_selectorLabels.tpl:12`), and
  the pods carry the same label (`classes/_deployment.tpl:68-70` for the Deployment selector, pod labels from the same
  helper). `suffix: web` changes only the Deployment name (`it-tools-web`), not the label.
- Old Deployment: it is no longer in the manifest, so Helm deletes it right after applying the new one (Helm client
  behaviour, derived, not read in this chart). A rollback re-creates the old name from the old chart for the same reason.
- Defaults that changed for it-tools: a new ServiceAccount `it-tools` and `automountServiceAccountToken: false`. The
  app does not talk to the API (derived from its values: no RBAC, no env for it).

## Result PR 134 (it-tools, landed 2026-12-21, reported by Larry)

New Deployment `it-tools-web` 1/1, Service `it-tools` and the route unchanged, route answers 200. No PVC, so the
PVC and primary-Service points above were not exercised by it; they are checked in the chart source only.

## Schedule

Owner decision of 2026-12-12: no production steps 2026-12-23 to 2027-01-03; nothing lands after 22-12 until 04-01.
Home-automation apps only between 01:00 and 06:00, one per night. Dates live in
`docs/design/track-f-cluster-update-plan-20261212.md` (F5b); this runbook holds no dates of its own.

## Recipe per app

Per app: one PR, one app, CI render diff read before landing. Common steps first, then the kind.

Common (every app, in this order)

1. Take a pre-state read (Larry or Heph with cluster access, read only): Deployment or StatefulSet name, pod labels,
   Service names and selectors, PVC names, Cilium policies that select the app.
2. Source: replace `chart.spec` (HelmRepository, 3.7.3) by `chartRef` to an `OCIRepository` `ocirepository.yaml` in the
   app folder, tag `5.4.0`, copy from `kubernetes/main/apps/tools/it-tools/app/`. When every app has moved, bump
   `components/app-template` and drop the per-app copies.
3. Every controller gets `suffix: <word>` (same word everywhere, `web` in PR 134) so Helm creates a new workload and
   deletes the old one, on upgrade and on rollback. This is what makes the label change safe.
4. Keep every other name: see the kind. Compare the CI render diff: Service names, PVC names and route backends must be
   unchanged.
5. ServiceAccount: delete any v3-style `serviceAccount: {create, name}` block, use `serviceAccount: {<id>: {}}` plus
   `controllers.<id>.serviceAccount.identifier`. Set `defaultPodOptions.automountServiceAccountToken: true` only for
   apps that call the Kubernetes API. Among the 33 only `database/dragonfly-operator` has an own `serviceAccount` block
   (measured, grep); it is an operator and needs the token.
6. Render old and new and compare them (section "Render old and new").
7. One app per Flux reconcile; read the checks below; next app.

Kind 1, without storage (12 apps): steps 1 to 7 only. Order inside: monitoring exporters first (small, no user), then
tour, lldap, onepassword-connect. Note that `lldap` and `onepassword-connect` have other apps depending on their Service
names (measured, grep): the Service name must not change. `zwave-js-ui` is a StatefulSet: do not use `suffix` (a new
StatefulSet name gives a new `volumeClaimTemplates` PVC name and loses the data). Instead delete the old StatefulSet with
an orphan cascade (kubectl delete with cascade set to orphan) in a change window, then reconcile; Larry or a human does this, not CI. Do zwave-js-ui after the rest
of kind 1 and take a snapshot first.

Kind 2, with PVC RWO (11 apps):

1. Snapshot of every PVC first (VolumeSnapshot), as in `home-assistant-upgrade.md` "Before".
2. Where the app has exactly one chart-made PVC (10 of the 11; minio uses `existingClaim` and is untouched): add
   `forceRename: <old name>` to that `persistence` item. Old name is `<release>-<identifier>`, for example `radarr-config`.
   Never use `existingClaim` for this: the old PVC belongs to the Helm release, and Helm deletes it when it leaves the
   manifest (`classes/_pvc.tpl:17-22`: the keep annotation only applies with `retain: true`).
3. Where `VOLSYNC_CLAIM` is set in `install.yaml`, it must equal the PVC name after the change (measured: it holds the old
   name for node-red, zigbee2mqtt, esphome, radarr).
4. The pod mounts the RWO volume. Correction to an earlier draft: Helm applies the new Deployment first and deletes the old one afterwards (derived, Helm behaviour), so for a short moment both exist. The new pod may sit in `ContainerCreating` with a Multi-Attach event until the old pod has terminated; on Ceph RBD that clears by itself. Do not treat that event as a failure within a few minutes.
5. Read after landing: PVC `Bound` with the original creation time, pod `Running`, VolSync last sync fresh.

Kind 3, network rule on the old label (4 apps: dispatcharr, jellyfin, immich, authelia; headscale is in kind 4):

1. Before or in the same PR, add the old label to the pods so the policy keeps matching:
   `controllers.<id>.pod.labels: {app.kubernetes.io/component: <id>}` (pod options, `lib/pod/metadata/_labels.tpl:20`).
2. Land. Read that the Cilium endpoint has the label and traffic still passes.
3. In a second PR switch the Cilium policies to `app.kubernetes.io/controller: <id>`, then remove the extra pod label.
4. Policies in other namespaces also count: `authelia` is referenced as a source in the open-webui and vikunja policies,
   `immich` in the immich-pg policy (measured, grep for `app.kubernetes.io/component`). Immich has three controllers
   (`server`, `machine-learning`, `valkey`): all three get `suffix` and the extra label.
5. Do not touch `family-ai/teamtest`, `envoy-gateway` podmonitor, `aiops`, `minio-lb` and `minio-audit`: their
   `component` labels are their own and not from the chart (measured).

Kind 4, with LoadBalancer (5 apps; Home Assistant is separate below):

1. The Service name must stay the same, or the new Service asks for the same address while the old one still holds it
   and stays pending until the old one is deleted. With one Service the name is kept by itself.
2. Two Services (`qbittorrent`, `headscale`): `qbittorrent` keeps `qbittorrent-app` and `qbittorrent-bittorrent` (both
   suffixed in v3 and v5). `headscale` has `app` marked `primary` and is `headscale` in v3 but becomes `headscale-app` in
   v5: add `forceRename: headscale` on that Service.
3. Apps with a PVC (`mosquitto`, `qbittorrent`, `headscale`) also follow kind 2. `headscale` also follows kind 3 (its
   Cilium policy selects on `component`).
4. These carry traffic from devices or other nodes: land at night (AGR-126) and read from outside the cluster, not only
   from the pod. `tesla-http-proxy`, `mosquitto` and `plex` are used by the family: possible user impact, ask Sander
   first (named stop 7).

Home Assistant, last, twin first:

1. `ha-twin` (kind 2) and `ha-twin/mosquitto` (kind 1) go first as the twin. Soak 24 h and run
   `hack/ha-twin/twin-check.sh`, as for an image change (`home-assistant-upgrade.md`).
2. Only after every other app and the twin are healthy: `home-assistant`. It has two chart-made PVCs, so `-config` and
   `-homedir` keep their names (itemCount is 2, `_determineResourceNameFromValues.tpl:22-26`), and one LoadBalancer Service
   that keeps its name. Follow `home-assistant-upgrade.md` "Before" (snapshots, `.storage` versions), land in the night
   window, read that the integration entities come back and the LoadBalancer answers from the LAN.
3. Home Assistant is the one with real user impact: Sander decides the moment (named stop 7).

## Render old and new

Needs helm 3.18 or newer; not the Mini (helm is not available to the agents there). Without such a machine, read the
flux-local diff in the job summary of the PR checks. That diff strips the chart label.

1. Save `spec.values` of the HelmRelease before and after the change as `old.yaml` and `new.yaml`, with
   `${SECRET_DOMAIN}` replaced by a dummy.
2. Render both, release name and namespace as in the cluster:

   ```bash
   helm template <app> app-template-3.7.3.tgz -n <ns> -f old.yaml > a.yaml
   helm template <app> app-template-5.4.0.tgz -n <ns> -f new.yaml > b.yaml
   diff a.yaml b.yaml
   ```

3. Expected: chart label, `component` to `controller`, Deployment name, new ServiceAccount,
   `automountServiceAccountToken: false`, `jobLabel`. A different Service, PVC, ConfigMap, port, route backend or env
   is a stop.

## Apps per kind (measured: `helmrelease.yaml` files with `version: 3.7.3`, 33 in total)

Kind is the heaviest that applies, order LoadBalancer, old label, PVC, none. "PVC rename" means exactly one chart-made
PVC, so it needs `forceRename`.

| Kind | App | Namespace | Chart-made PVC | PVC rename | LB | Old label rule | Controllers/Services |
|---|---|---|---|---|---|---|---|
| 1 | dragonfly-operator | database | - | no | no | no | 1/1, needs API token, own SA block |
| 1 | mosquitto (twin) | ha-twin | - | no | no | no | 1/1 |
| 1 | esphome-pqc-proxy | home-automation | - | no | no | no | 1/1 |
| 1 | tesla-public-key | home-automation | - | no | no | no | 1/1 |
| 1 | zwave-js-ui | home-automation | - | no | no | no | 1/1, StatefulSet (special) |
| 1 | blackbox-exporter | observability | - | no | no | no | 1/1 |
| 1 | network-ups-tools | observability | - | no | no | no | 1/1 |
| 1 | nut-exporter | observability | - | no | no | no | 1/1 |
| 1 | speedtest-exporter | observability | - | no | no | no | 1/1 |
| 1 | lldap | security | - | no | no | no | 1/1 |
| 1 | onepassword-connect | security | - | no | no | no | 1/1 |
| 1 | tour | tools | - | no | no | no | 1/1 |
| 2 | pgadmin | database | config | yes | no | no | 1/1 |
| 2 | ha-twin | ha-twin | config | yes | no | no | 1/1, the twin |
| 2 | esphome | home-automation | config | yes | no | no | 1/1 |
| 2 | evcc | home-automation | data | yes | no | no | 1/1 |
| 2 | node-red | home-automation | config | yes | no | no | 1/1, controller id `main` |
| 2 | scrypted | home-automation | config | yes | no | no | 1/1 |
| 2 | zigbee2mqtt | home-automation | config | yes | no | no | 1/1 |
| 2 | calibre | media | config | yes | no | no | 1/1 |
| 2 | radarr | media | config | yes | no | no | 1/1 |
| 2 | readarr | media | config | yes | no | no | 1/1 |
| 2 | minio | storage | existing claim `data` | no | no | no | 1/1 |
| 3 | dispatcharr | dispatcharr | existing claim `data` | no | no | yes | 1/1 |
| 3 | jellyfin | jellyfin | existing claim `config` | no | no | yes | 1/1 |
| 3 | immich | photos | - | no | no | yes | 3/3 |
| 3 | authelia | security | - | no | no | yes (as source in other namespaces) | 1/1 |
| 4 | mosquitto | home-automation | data | yes | yes | no | 1/1 |
| 4 | tesla-http-proxy | home-automation | - | no | yes | no | 1/1 |
| 4 | plex | media | existing claims `config`, `cache` | no | yes | no | 1/1 |
| 4 | qbittorrent | media | config | yes | yes | no | 1/2 |
| 4 | headscale | network | data | yes | yes | yes | 1/2, primary Service renamed |
| HA | home-assistant | home-automation | config, homedir | no (two) | yes | no | 1/1 |

Counts: kind 1 = 12, kind 2 = 11, kind 3 = 4, kind 4 = 5, Home Assistant = 1, total 33.

## Read after each landing (per app)

1. `HelmRelease` Ready, revision shows 5.4.0, no rollback event.
2. New workload `<id>-<suffix>` ready, old workload gone, no leftover ReplicaSet.
3. Service endpoints are not empty, route is `Accepted` and `ResolvedRefs`, one request through the route answers.
4. Apps with a ServiceMonitor: the target is up in Prometheus and its `job` label is what rules and dashboards expect.
5. For kind 2 to 4: PVC names and ages unchanged, policy endpoints still selected, LoadBalancer answers.

## Way back

- Per app: revert the PR. Flux applies chart 3.7.3 again; the suffixed workload leaves and the old name returns, which
  works because the names differ. If the HelmRelease already tried a rollback (`remediation.strategy: rollback`), it
  reaches the same state.
- PVCs kept their names with `forceRename`, so both directions mount the same data. Without it a rollback would find
  the old claim already deleted: that is why the snapshot comes first.
- Cilium policies: step 1 of kind 3 keeps both labels on the pods, so a revert needs no policy change.
