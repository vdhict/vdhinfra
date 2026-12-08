# onepassword-connect-tls: TLS between External Secrets and 1Password Connect

Author: Hephaestus (k8s-engineer)
Work item: wq-284 (PQC programme, `chg-2026-12-03-004`, largest finding of 03-12)
Date: 2026-12-05
Status: **plan B** (2026-12-08), one commit on branch `feat/onepassword-connect-tls-planb`, not pushed, for Argus's
re-review (NO-GO 2026-12-08T06:09:27Z asked for it). The phased plan below (sections "Rollout" and "Other Connect clients"
of 2026-12-05) is history: phase 1 (`a406aab9`) was applied 2026-12-05 06:35Z and reverted (`05f79650`) because
Connect 1.8.2 stops serving HTTP once TLS is configured. See "Plan B".

## Problem

The ESO controller (namespace `security`, 3 replicas) reads every secret from 1Password Connect at
`http://onepassword-connect.security.svc.cluster.local` (port 80). Cilium node-to-node encryption is off
(`enable-ipsec` and `enable-wireguard` are empty in `cilium-config`). When ESO and Connect run on different nodes,
the bearer token and every secret value therefore cross the LAN in plaintext. Anyone who can sniff the server LAN
can read them, and anyone who records the traffic can read it later.

## Measured facts (2026-12-05)

| Fact | Value | How |
|---|---|---|
| Connect API image | `1password/connect-api:1.8.2`, binary built with **go1.25.7**, CGO on, no `DefaultGODEBUG` in buildinfo | registry blob, Go buildinfo parsed (binary not run) |
| Connect TLS settings | `OP_HTTPS_PORT` in the binary, image exposes 8080/8443; cert and key env names `OP_TLS_CERT_FILE` / `OP_TLS_KEY_FILE` come from vendor docs and the binary strings (`OP_TLS_` + `CERT_FILE`/`KEY_FILE`); `OP_TLS_DOMAIN` is the Let's Encrypt mode (not used) | strings in the binary |
| ESO | chart and image v2.15.0, **go1.27.3**, CGO off, `connect-sdk-go v1.5.3`, no `DefaultGODEBUG`; the image sets `SSL_CERT_FILE` (distroless bundle at `/etc/ssl/certs/ca-certificates.crt`) | registry blob + buildinfo |
| ESO onepassword provider | CRD fields are only `auth`, `connectHost` and `vaults`. There is **no `caBundle`/`caProvider`** and no skip-verify option | `kubectl explain clustersecretstore.spec.provider.onepassword` |
| Stores (all `http://`, all Ready) | ClusterSecretStores `onepassword-connect` (home-infra), `onepassword-mypka`, `onepassword-devtenant-build`, `onepassword-devtenant-ops`; SecretStores `devtenant-build/onepassword-devtenant-devapp`, `lab-passkey/onepassword-lab-passkey`, `lab-passkey/onepassword-lab-passkey-devapp`, `lab-passkey-dotnet/…-devapp`, `lab-passkey-dotnet-maxsession/…-devapp`, `passkey-point-e2e/onepassword-passkey-point-dev` | `kubectl get clustersecretstore,secretstore -A` |
| cert-manager | v1.21.3, installed by the bootstrap helmfile; only ACME ClusterIssuers; namespaced self-signed CA Issuers already exist elsewhere (family-ai, vikunja, lab-passkey: same pattern as here) | live + repo |
| Reloader | v1.4.14, default args (no reload-on-create) | live |
| Probe client | `curlimages/curl:8.17.0` (pinned digest already in the repo): Alpine 3.22.2, OpenSSL default group list starts with `X25519MLKEM768` | libssl strings |

## Design

### Certificate chain (`kubernetes/main/apps/security/onepassword-connect/pki/`)

```
Issuer onepassword-connect-selfsigned (selfSigned)
  -> Certificate onepassword-connect-ca  (isCA, ECDSA P-256, 10y, rotationPolicy Never,
                                           nameConstraints critical: permitted DNS = the 4 Connect names) -> Secret onepassword-connect-ca
     -> Issuer onepassword-connect-ca (ca)
        -> Certificate onepassword-connect-tls (ECDSA P-256, 90d, renewBefore 30d, rotationPolicy Always)
           SANs: onepassword-connect, .security, .security.svc, .security.svc.cluster.local
           -> Secret onepassword-connect-tls
```

- Every Issuer is **namespaced** (`security`). A ClusterIssuer would let anyone who may create a Certificate in any
  namespace mint a cert for Connect's name, and ESO would trust it.
- Its own Flux Kustomization, `onepassword-connect-pki`, which depends on `cert-manager`. `onepassword-connect` and
  `external-secrets` both depend on it. This adds no cycle: cert-manager comes from the bootstrap helmfile and its
  issuers use SOPS, not ESO.

### Server (Connect, app-template 3.7.3)

- The `api` container gets `OP_HTTPS_PORT=8443`, `OP_TLS_CERT_FILE=/tls/tls.crt` and `OP_TLS_KEY_FILE=/tls/tls.key`.
  The Secret is mounted read-only, mode 0440 with group 999 (fsGroup), and only in `api` (not in `sync`).
- Plan B: the Service has ONE port, `https`, 443 -> 8443. Port `http` 80 is removed: nothing listens on it once TLS
  is on (measured 2026-12-05). All probes (startup, liveness, readiness) are HTTPS on 8443.
- Leaf renewal changes the Secret. `reloader.stakater.com/auto: "true"`, already on the controller, restarts Connect,
  which then loads the new cert. Connect has 1 replica, so this means about 30 s with no Connect every 60 days.
  ESO retries, and existing Secrets stay as they are.

### Client trust (ESO controller)

The provider has no CA field, so trust goes into the controller's Go root pool:

- `extraEnv SSL_CERT_DIR=/etc/ssl/connect-ca`. Go still loads `SSL_CERT_FILE` (the public bundle) and adds every
  file in `SSL_CERT_DIR`.
- `extraVolumes`: Secret `onepassword-connect-ca`, **items `ca.crt` only** (the CA key is never mounted), and
  `optional: true`. If the CA is missing, ESO still starts. The https stores then fail verification, which is
  fail-closed: verification is never skipped.
- `deploymentAnnotations secret.reloader.stakater.com/reload: onepassword-connect-ca`. Go reads its roots once per
  process, so a CA change restarts the controller.
- Only the main controller gets these settings. The webhook and cert-controller never talk to Connect (verified in
  the rendered chart).
- The trust is controller-wide: the CA is added to the pool for every https call ESO makes. Argus F1 bounds this.
  The CA carries **critical `nameConstraints`** that permit only the 4 Connect DNS names, so Go rejects a cert from
  this CA for any other host, whoever created it. cert-manager v1.21.3 has `NameConstraints` as Beta and on by
  default, so no feature-gate change is needed. The API server dry run keeps the field. The phase-1 check reads it
  back from `ca.crt` (critical, exactly 4 names).

### Rejected alternatives

- `insecureSkipVerify`: the onepassword provider does not offer it, and we would never use it.
- trust-manager: a new controller just to distribute one CA within one namespace.
- Cilium WireGuard/IPsec node encryption: a cluster-wide high-risk change with node restarts. It is complementary
  (wq for the rest of the plaintext east-west), not a replacement for end-to-end TLS to the secret store.
- Let's Encrypt (`OP_TLS_DOMAIN`): Connect would need a public name and outbound ACME; the cluster-internal name
  cannot be validated.

## Post-quantum note

- The server is Go 1.25.7 and the client Go 1.27.3. Neither has a `DefaultGODEBUG` in buildinfo, and neither
  Deployment sets `GODEBUG`. Since Go 1.24, `crypto/tls` offers and prefers the hybrid **X25519MLKEM768** for
  TLS 1.3 by default. So ESO -> Connect will negotiate the hybrid key exchange with no extra settings. This covers
  "record now, decrypt later", the threat that matters for secret values in transit.
- Authentication stays classical (ECDSA P-256). Neither cert-manager nor Go x509 offers ML-DSA today. Breaking it
  takes an active attacker during the session, not a retroactive one.
- **Measured 2026-12-05 (phase 1): Connect 1.8.2 does NOT negotiate X25519MLKEM768** (x25519 / P-256 only; it sets
  its own curve list). So ESO -> Connect is classical ECDHE today. Plan B still removes the plaintext; the PQ claim
  for this hop is withdrawn until a Connect release changes it. The check records the negotiated group as INFO.
- Evidence, reported as two separate claims (Argus F4):
  - **Connect side, measured on the wire.** The post-check probe (curl with OpenSSL 3.5, which offers
    X25519MLKEM768 first) must see `SSL connection using TLSv1.3 / … / X25519MLKEM768`.
  - **ESO side, from build info.** go1.27.3 with no `DefaultGODEBUG`, and no `GODEBUG` env, which the check enforces.
    This is not measured on the wire.

## Rollout (history, 2026-12-05)


Run every phase as: merge that commit to main -> Flux reconciles -> `hack/ops/connect-tls-check.sh <phase> --revert <sha>`
(with `REPO` = clean checkout of main). On FAIL the script reverts that commit **locally only and stops**: no push and
no reconcile. A revert that fails midway is aborted with `git revert --abort`, and REPO stays unchanged (Argus F2).
Atlas pushes the revert through the pre-push gate. Phase 1 also has HelmRelease remediation. One change-log
line per phase. Snapshot: none is needed. There is no PVC and the Connect state is an emptyDir re-synced from
1Password. Before phase 1, take a read-only capture of all store and ExternalSecret Ready states as the baseline.

| Phase | Commit | Change | Canary / check | Rollback |
|---|---|---|---|---|
| 1 | `a406aab9` | pki chain; Connect HTTPS on 8443 next to HTTP 80; Service port 443 | Built-in: **startup probe on HTTPS + readiness on HTTP**. The new pod only becomes Ready if both listeners work. Otherwise the RollingUpdate keeps the old pod and the Helm upgrade fails into remediation rollback. Check: certs Ready, **CA Name Constraints critical, exactly 4 names**, TLS 200 with `verify=0` against our CA (proves the cert/key settings; F3), X25519MLKEM768, no-CA refused (rc 60), HTTP still 200, all 10 stores still Ready | HelmRelease remediation; `--revert a406aab9` |
| 2a | `59278984` | ESO trusts the CA (env + ca.crt mount + reloader); external-secrets depends on pki | ESO rollout complete, `SSL_CERT_DIR` present, all stores still Ready (still http) | `--revert 59278984` |
| 2b | `8bcbaf3a` | **canary** ClusterSecretStore `onepassword-connect-tls-canary`: https, home-infra, namespace `security` only, no consumers, own Kustomization | Store Ready = ESO validated the vault list through Connect over verified TLS, with auth, and copied no secret | `--revert 8bcbaf3a` (only that Kustomization goes not-Ready) |
| 2c | `0e37d428` | `onepassword-mypka`, `onepassword-devtenant-build`, `-ops` to https (own isolated Kustomizations) | Stores Ready + **forced sync** of one ExternalSecret per store: fresh `refreshTime`, Ready=True | `--revert 0e37d428` |
| 2d | `ae8f9122` | `onepassword-connect` (home-infra; almost every app) to https | Store Ready + forced sync | `--revert ae8f9122` |
| 2e | `3b1c1648` | 6 namespaced Passkey SecretStores to https | Stores Ready + forced sync. **Passkey review (AGR-087) before merge**; asleep, so no tenant traffic | `--revert 3b1c1648` |
| 3 | `91a1a58a` | CiliumNetworkPolicy `onepassword-connect-ingress`: only TCP 8443, from the ESO controller and the check pod; probes to HTTPS; canary store and its Kustomization removed | HTTP from a pod is **blocked**, TLS works, every store is Ready with a forced sync, the canary is gone, and `kubectl port-forward svc/onepassword-connect :80` still returns 200 | `--revert 91a1a58a` |

If a store breaks, impact is limited. ESO keeps the existing target Secrets when the provider errors; only refreshes
stop. `deletionPolicy: Delete` acts only on a remote "not found", not on a connection or TLS error.

If phase 1 shows that Connect stops serving HTTP once TLS is configured, the pod never becomes Ready, the
remediation rolls back, and nothing breaks. Plan B is then a single merge of 1 + 2a + 2b..2e. ESO refreshes pause for
the minutes the rollout takes, and the Secrets stay in place.

"Disable HTTP": the server has no switch to drop the listener (`OP_HTTP_PORT` unset falls back to its default
port). Phase 3 therefore closes it **on the network** with Cilium and keeps it only inside the pod.

## Plan B (2026-12-08): one commit, one revert unit

Why: phase 1 proved there is no "HTTPS next to HTTP" state, so the phased migration cannot keep every client
working between phases. Plan B switches the server and every client in ONE commit, so one `git revert` restores
today's state exactly.

### Contents of the commit

| Part | Files | Change |
|---|---|---|
| 1 (re-applied `a406aab9`) | `security/onepassword-connect/{install.yaml,pki/}` | pki chain in Kustomization `onepassword-connect-pki` (dependsOn cert-manager); `onepassword-connect` dependsOn it |
| 1 + probes | `security/onepassword-connect/app/helmrelease.yaml` | `OP_HTTPS_PORT=8443` + `OP_TLS_CERT_FILE/KEY_FILE`; startup, liveness, readiness **all HTTPS on 8443**; Service only `https` 443 -> 8443; leaf mounted read-only in `api` only |
| 2a | `security/external-secrets/{app/helmrelease.yaml,install.yaml}` | ESO controller `SSL_CERT_DIR=/etc/ssl/connect-ca`, projection of `ca.crt` only (`optional: true`: fail closed), reloader on the CA Secret; `external-secrets` dependsOn `onepassword-connect-pki` |
| stores | 4 ClusterSecretStores (`onepassword-connect`, `-mypka`, `-devtenant-build`, `-devtenant-ops`), 6 SecretStores (devtenant-build devapp, passkey-point-e2e (`e2e-secrets.yaml`), lab-passkey x2, lab-passkey-dotnet, lab-passkey-dotnet-maxsession) | `connectHost: https://onepassword-connect.security.svc.cluster.local`. No `insecureSkipVerify` (the provider has none) |
| devtenant CronJob | `devtenant/base/app/{refresh-contractor-new-cronjob.yaml,connect-ca.yaml,kustomization.yaml}` | `OP_CONNECT_HOST=https://…`, `NODE_EXTRA_CA_CERTS=/etc/ssl/connect-ca/ca.crt` from ConfigMap `devtenant-build/onepassword-connect-ca` (public CA cert, pinned in Git, not optional). Still suspended |
| devtenant netpols | `devtenant/network-policies/app/{devtenant-build,devtenant-ops,kustomization}.yaml` | egress to Connect TCP 80 -> **8443** (pod port after the service translation) |
| port-forward clients | see "Port-forward clients" | port-forward `:443`, `--cacert` the cluster CA, `--resolve` on the Connect name |
| check | `hack/ops/connect-tls-check.sh` | modes `baseline` and `planB` (below) |

The CA: the phase-1 Secrets `onepassword-connect-ca` / `-tls` were left behind by the revert (the Certificates were
pruned, the Secrets are not). Their annotations match the Certificate spec, so cert-manager adopts them without a
reissue: the CA stays `sha256 CC:12:93:AD:…:70:43` (2026-12-05, 10 y, critical nameConstraints, 4 names), which is
the value pinned in two public ConfigMaps (Argus C1): `security/onepassword-connect-ca-public` (in `pki/`, read by
every client outside ESO) and `devtenant-build/onepassword-connect-ca` (CronJob). No client reads the CA Secret:
a Secret read sends the CA key to the client process even when kubectl prints only `ca.crt`. The check compares
both pins with the live CA inside its probe Job, where the kubelet projects `ca.crt` only.

### Canary and automatic rollback (`hack/ops/connect-tls-check.sh`)

1. Before the push: `connect-tls-check.sh baseline` (read-only): stores, every ExternalSecret on a 1Password store
   with its Ready state (2 are already SecretSyncedError on 2026-12-08 and are excluded from the trigger). It reads
   no Secret (Argus C2).
   It also records the **canary per store** (`CANARY` lines): a Ready ExternalSecret with `refreshPolicy` Periodic
   and a non-zero `refreshInterval` (security namespace first, then by name). A store without one gets store-Ready
   after a re-validate only, logged as "no sync proof". planB and the rollback readback use exactly these canaries.
   Run 2026-12-08 08:08Z: the old choice took `devtenant-build/devtenant-dev-write-tokens` (refreshInterval 0),
   which a force-sync never refreshes, on https and on http alike: a false FAIL (rolled back, `bad856d8`) and a
   false ROLLBACK-FAILED. The 9 other canaries and every TLS check PASSed on https.
2. Push the plan-B commit, then at once `connect-tls-check.sh planB --sha <sha> --baseline <file> --revert`.
3. **Settle** (≤ 15 min): Flux source past `<sha>`, every Kustomization that carries a file of the commit plus the
   Connect/ESO chain applied it and is Ready, Connect HelmRelease Ready. Early trigger: a store already on https that
   stays not Ready for 5 min. If Connect's HTTPS listener fails, the HTTPS probes keep the old pod, the HelmRelease
   remediation rolls Connect back, the stores Kustomization never applies, and the settle times out -> rollback.
4. **Checks**: certificates Ready, CA nameConstraints (critical, exactly 4 names), Connect + ESO rolled out, ESO has
   `SSL_CERT_DIR`, probe Job (https with the CA 200 + verify 0; without the CA rc 60; plain HTTP refused; sha256 of
   the live `ca.crt` body computed in the Job = the same hash of both pinned ConfigMaps), the commit touches 0
   `*.sops.yaml` (offline proof that the Connect token is unchanged, Argus C2), every store Ready on https, and a
   **forced sync of one
   ExternalSecret per store** (`force-sync=<epoch>` annotation; security-namespace ES preferred, e.g.
   `security/onepassword-mypka-token` on `onepassword-connect`): fresh `refreshTime` and Ready=True.
5. **Window** (10 min, poll 30 s): trigger on any 1Password store not Ready or not https, or any ExternalSecret
   that was healthy in the baseline going Ready=False / SecretSyncedError.
6. **Rollback** on any FAIL: `git revert <sha>` (keeping `hack/ops/connect-tls-check.sh` and this design note as they are on main: the
   push after `bad856d8` is two commits, re-apply + check fix, and `--sha` is the re-apply) on a detached `origin/main` in a dedicated worktree, gitleaks,
   push to main through the normal pre-push gate (3 tries if main moved), Flux reconcile of the touched
   Kustomizations, then readback: Connect rolled out, **every store Ready on http** and one forced sync per store.
   Timings: settle ≤ 15 min, window 10 min, rollback ≤ 25 min (push + Flux ≤ 15, readback ≤ 10). Every step is
   timestamped in the evidence file. Exit 4 = the rollback itself failed: Atlas reverts by hand.
   This supersedes F2 (local revert only, 2026-12-05): Argus 2026-12-08 point 3(c) asks for revert + push +
   reconcile in the script, and AGR-109 makes the automatic rollback the gate.
7. During the window ESO keeps every target Secret (provider errors never delete; `deletionPolicy: Delete` acts on a
   remote "not found" only). Only refreshes pause.

Dry run: against main without the commit, `planB --sha <branch sha>` prints `RESULT NOT-APPLIED` and exits 3
without touching the cluster.

### Port-forward clients

All of them read the pinned public CA with `kubectl -n security get configmap onepassword-connect-ca-public -o
jsonpath='{.data.ca\.crt}'` (Argus C1; never the CA Secret),
port-forward `svc/onepassword-connect :443` on 127.0.0.1, and connect to `https://onepassword-connect.security.svc.cluster.local:<port>`
with `--resolve <name>:<port>:127.0.0.1 --cacert <ca> --noproxy '*'` (curl) or an SNI + hostname-checked
`ssl.create_default_context(cafile|cadata=<ca>)` (Python; only this CA, no system roots). Local test
2026-12-08 with a CA carrying the same critical nameConstraints: macOS curl 8.7.1/LibreSSL and Python/OpenSSL 4.1.1
-> 200; without the CA rc 60; a leaf for another name from the same CA refused ("permitted subtree violation").

| Script | Change |
|---|---|
| `hack/ops/chg-2026-10-21-001-dsm.sh` | CA to `$STATE_DIR/connect-ca.crt` (0700 dir); port-forward `:443`; health wait over https; inline Python uses the SNI/hostname-checked opener |
| `hack/ops/chg-2026-11-04-004-forge-oidc-secret.py` | CA held in memory (`cadata`), port-forward `--address 127.0.0.1 … :443`, SNI/hostname-checked opener, no proxies |
| `hack/ops/chg-2026-10-21-012-dotnet-desk-7e090d0-build-sign.sh`, `…-e2e-aee4e84-build-sign.sh` | CA to the run's 0700 `$KWORK`; `:443`; `cget` with `--cacert/--resolve` |
| `hack/ops/chg-2026-10-28-002-forge-bot-token.sh` | CA to the run's dir `$A`; `:443`; `cget`, PUT and POST with `--cacert/--resolve` |
| pka-wires `passkey-point-ts-ref/scripts/release/sign-images.sh` (Mack's repo, own branch `fix/sign-images-connect-tls`) | same as the build-sign scripts; tests updated (:443, https + --resolve + --cacert, no --insecure) + a fail-closed test for a CA Secret without one certificate; 12/12 pass |

### Passkey (AGR-087)

The 6 namespaced Passkey stores, `e2e-secrets.yaml`, the CronJob and the devtenant netpols are in the commit for
consistency: left on http they would fail closed at the next wake. Passkey is asleep (CronJob suspended), so no
tenant traffic moves. Mack's team reviews this part before the next wake.

## Other Connect clients (history, 2026-12-05; superseded by Plan B)

Superseded: plan B carries the devtenant CronJob, netpol and CA changes itself (section "Plan B" / "Passkey"), and
the `onepassword-connect-ingress` CNP of the old phase 3 does not exist (phase 3 was never applied).

| Client | Path | After phase 3 |
|---|---|---|
| `hack/ops/chg-2026-10-21-001-dsm.sh`, `chg-2026-10-21-012-*-build-sign.sh` (2), `chg-2026-10-28-002-forge-bot-token.sh` | `kubectl port-forward svc/onepassword-connect :80`, then `http://127.0.0.1:<port>` | Unchanged and still fine. The hop is kubectl -> API server (TLS) -> kubelet (TLS) -> the pod's own loopback, so it never crosses the LAN in plaintext and is not subject to the CNP. Moving them to https would need a 127.0.0.1 SAN, which adds nothing. Phase 3 check proves the port-forward still works. |
| devtenant CronJobs (`devtenant-refresh-contractor-new`, Passkey e2e) | Node SDK direct to `http://onepassword-connect…` (`OP_CONNECT_HOST`), netpols allow TCP 80 | **Suspended** (Passkey asleep). After phase 3 they fail closed. Wake actions for `docs/runbooks/passkey-point-wake.md`: `OP_CONNECT_HOST=https://…`, the CA in the tenant namespace + `NODE_EXTRA_CA_CERTS`, devtenant netpols 80 -> 8443, and one `fromEndpoints` rule in `onepassword-connect-ingress`. These go under Passkey review, not in this branch. |
| myPKA tenant | Only through ClusterSecretStore `onepassword-mypka` (ESO) | Covered by 2c. |

## Rotation

- **Leaf** (90 d): automatic. cert-manager re-keys 30 d before expiry, and reloader restarts Connect. Nothing changes
  for ESO (same CA). Watched by the existing PrometheusRule `observability/aiops` (`CertificateExpiresIn30d` with a failed
  renewal, `CertificateExpiresIn7d`; neither filters on namespace, measured 2026-12-05).
- **CA renewal** (10 y, renewed at 2/3): `rotationPolicy: Never` keeps the key and subject, so existing leaves still
  verify. Reloader restarts ESO, which reloads its roots.
- **CA key rotation** (compromise or algorithm change, manual):
  1. Create a second CA chain next to the first (`…-ca-2`) and project both `ca.crt` files into `/etc/ssl/connect-ca`.
  2. Point the leaf Issuer at `…-ca-2` and force a reissue; Connect restarts.
  3. Run `connect-tls-check.sh planB` (and refresh both pinned CA ConfigMaps).
  4. Remove the old CA projection.
  Every step is one commit with the same checker.

## Open points for Argus

1. Closed (F1). Only cluster-admin and cert-manager may create Certificate/CertificateRequest in `security`,
   measured by Argus. Critical `nameConstraints` are on the CA. No feature-gate change was needed: Beta and on by
   default since cert-manager 1.17.
2. The CA private key lives in Secret `security/onepassword-connect-ca`. The ESO service account can already read
   every Secret, so this adds no new reader. It is the same pattern as the existing namespaced CAs.
3. Closed (F2), superseded 2026-12-08 by Argus point 3(c): `planB --revert` reverts, pushes and reconciles itself;
   a revert that does not apply cleanly is aborted and reported (exit 4).
4. Bootstrap order now runs cert-manager -> onepassword-connect-pki -> external-secrets. A broken cert-manager
   Kustomization blocks ESO reconciliation, but not running ESO pods.
