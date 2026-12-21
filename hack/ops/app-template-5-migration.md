# Migrating an app from bjw-s app-template 3.7.3 to 5.4.0

Trial and evidence: it-tools (PR 134), measured with `helm template` 3.7.3 vs 5.4.0 on 2026-12-21.
Charts: 3.x comes from HelmRepository `bjw-s` (old path); 4.x and 5.x from `oci://ghcr.io/bjw-s-labs/helm/app-template`.

## What breaks (common lib 4.0.0 and 5.0.0 release notes)
- Label `app.kubernetes.io/component` is now `app.kubernetes.io/controller` (pods, Deployment, Service selector).
  A Deployment selector is immutable, so an in-place upgrade fails.
- Resource names are standardised: `<release>` for the single controller whose name equals the release, else `<release>-<id>`.
  The it-tools render kept Service `it-tools` and the HTTPRoute backend `it-tools`; verify per app, never assume.
- 5.x: serviceAccount created per release and `automountServiceAccountToken: false` by default (3.x: `default` SA, token mounted).
- 4.x: serviceAccounts no longer get a static token. 5.x: rawResources use a `manifest` wrapper; ServiceMonitor `jobLabel`
  defaults to `app.kubernetes.io/name` (the Prometheus `job` label can change). Needs Helm 3.18+ and Kubernetes 1.31+.

## Steps
1. Values: add `suffix: web` to every controller (new Deployment name, Helm creates it and deletes the old one).
   Rollback works the same way. If a controller has a Service with `controller:`, leave the key as is.
2. Source: add `app/ocirepository.yaml` (tag 5.4.0, layerSelector as in tools/it-tools) and list it in the app kustomization.
   In the HelmRelease replace `chart.spec` with `chartRef: {kind: OCIRepository, name: <app>}`.
3. Needs the token? (operators, anything calling the Kubernetes API): set `defaultPodOptions.automountServiceAccountToken: true`
   or a `serviceAccount` with the needed RBAC. Check with `grep -rn "serviceaccount\|kubernetes.default" <app>`.
4. NetworkPolicy and selectors: `git grep -n "app.kubernetes.io/component" -- kubernetes` must show nothing for this app
   (policies, ServiceMonitor, PodMonitor, Probe, dashboards). Rewrite to `app.kubernetes.io/controller` or `app.kubernetes.io/name`.
5. Persistence: PVC `<release>-<id>` and `existingClaim` names stayed the same in the test render; confirm by diffing
   `claimName` and `kind: PersistentVolumeClaim` in step 6. A changed PVC name means stop: it would create an empty volume.
6. Render diff (no helm on the Mini: use any machine with helm 3.18+, a throwaway binary in a temp dir is fine):
   `helm template <app> app-template-3.7.3.tgz -f old-values.yaml -n <ns> > a.yaml`
   `helm template <app> app-template-5.4.0.tgz -f new-values.yaml -n <ns> > b.yaml; diff a.yaml b.yaml`
   (values = `spec.values` of the HelmRelease, `${SECRET_DOMAIN}` replaced by a dummy). Expected diff: chart label, component to
   controller, Deployment name, new ServiceAccount, `automountServiceAccountToken: false`. Anything else (Service name,
   PVC, ports, route backend, env) is a stop.
7. Canary: one app per PR, lowest risk first, non-family, no storage. Merge in the night window (AGR-126). Never two apps in one PR.

## Post-checks
- `flux get hr -n <ns> <app>` Ready, chart app-template 5.4.0; `kubectl -n <ns> get deploy,po,svc,httproute`
- old Deployment gone: `kubectl -n <ns> get deploy` shows only `<app>-web`; no pod with the old ReplicaSet.
- `kubectl -n <ns> get endpoints <svc>` has addresses; open the URL or `curl -skI https://<host>`.
- Metrics apps: `job` label in Prometheus unchanged (jobLabel default moved to name).
- `git grep -n "chart: app-template" -- <app dir>` empty.

## Rollback
`git revert <merge commit>` and push through the normal PR path: Flux rolls the HelmRelease back to 3.7.3, Helm recreates the
old Deployment and removes `<app>-web`. Expect one short gap while pods swap; probes decide how long. Data (PVC) is untouched.
If Helm is stuck: `flux suspend hr`, fix on a branch, `flux resume hr` (no `upgrade.force`: it does not do this, see PR 134).
