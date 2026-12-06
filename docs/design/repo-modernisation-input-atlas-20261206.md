# Repo modernisation: input from the infra team (tsk-2026-12-06-301)

- Status: **input** for the owner's plan (the planner reads the repo read-only). Not a decision (AGR-072).
- Author: Daedalus for Atlas, 2026-12-06. Measured at 2026-12-06T10:47Z on origin/main `f6639a67` and on the live
  cluster (read-only `kubectl`). Nothing was changed.

## 1. Outdated choices that will hinder us (example + measurement)

| # | Choice | Measurement / example | Why it hinders a Home OS cloud project |
|---|---|---|---|
| O1 | Ops records in the public main repo | 1307 of 3064 files are `ops/evidence`; 245 are `docs/health-reports`. Of 221 commits in 14 days, 59 touch `ops/` and only 96 touch `kubernetes/` | The cloud project's context and history fill with log noise; evidence is the riskiest content to hand a cloud model |
| O2 | Mixed scopes under one Flux root with full trust | 29 namespace dirs in `kubernetes/main/apps`: house, family, the lab (`lab-passkey` x3, `devtenant`, `pp-ci`), `mypka`. 19 lab Kustomizations run as kustomize-controller (cluster-admin) with `decryption: sops` (home age key) and `cluster-secrets` substitution. Only `mypka` uses the tenant pattern (own SA, label excluded from the defaults patch in `cluster/cluster-apps.yaml`) | A "house" PR and a "lab" PR land in the same tree and trust domain; you cannot give a path allowlist a clean boundary |
| O3 | No server-side gate on `main` | Rulesets: `[]`. Only 2 workflows (`cluster-wires-pin-guard.yml`, `build-cluster-health-image.yml`); no PR CI runs `kubeconform`/`flux-local`/yamllint. The client, family and gitleaks gates live only in the local `hack/git-hooks/pre-push` | A cloud PR never runs local hooks. Today nothing on GitHub would stop a bad merge |
| O4 | Every actor pushes straight to `main` | The owner's account, Atlas ops-log, argus-bot, cluster-health-bot, the Mini app and Renovate all push to `main`. Branch protection added naively breaks all of them | Protection needs an explicit bypass list, designed up front |
| O5 | Renovate gone quiet (AGR-029) | Last Renovate merge 2026-11-20; dashboard issue #1 last updated 2026-11-25; 0 open Renovate PRs | Version drift builds up under the new project |
| O6 | Platform versions | Talos v1.12.6 / Kubernetes v1.35.3 (`talos/talenv.yaml`, nodes read back). The local talosctl is already 1.13.5. K8s 1.35 approaches the end of upstream patch support (date unverified) | Plan the upgrade before adding new work, not during it |
| O7 | Half-built LAB VLAN | UniFi zone `Lab` (VLAN 60) and Talos `enp89s0.60` on node02/03 exist, and Cilium `vlan-bpf-bypass=60` is live. But Multus is absent (no NAD CRD), and the lab routes through `envoy-internal` on CLIENT-VLAN. `docs/design/lab-vlan.md` is on no branch | Security-relevant config that isolates nothing. Finish it or remove it |
| O8 | `pp-ci` PSA `enforce: privileged` on house nodes | Namespace labels read back | A privileged CI runner shares nodes with HA, z2m and postgres16 |
| O9 | Change history inside manifests | e.g. `apps/mypka/wires/source/gitrepository.yaml`: about 40 comment lines of pin history | A model, or a person, cannot see the config for the narrative. History belongs in the log or an ADR |
| O10 | Repo hygiene (part A) | Main checkout on `chore/ops-thanos-decom`; 367 local branches, 133 worktrees; dream-house docs on no branch | A cloud project reads `main`. Uncommitted design work is invisible to it |
| O11 | HA logic is not in Git | `home-automation/home-assistant` holds only the HelmRelease, ExternalSecrets and rules. Automations and packages live on the PVC (WS API) | The Home OS "code" has no repo home yet. **This is what the cloud project actually needs** |
| - | Not outdated, keep | The `install.yaml` pattern, the bjw-s app-template, SOPS+ExternalSecrets, digest pinning | - |

Also check: `weave-gitops` (its vendor ceased in 2024). flux-operator ships its own UI, so this is a removal candidate.

## 2. C: is the lab separate from the house? No. The lab is namespaces on the house cluster.

| Layer | Shared or isolated (measured) |
|---|---|
| Cluster, nodes | **Shared.** Same 6 nodes and Kubernetes API. There is no nodeSelector or taint for the lab. It is asleep now: 8 Deployments at 0/0, both CNPG clusters hibernated |
| Storage | **Shared.** `rook-ceph-block` PVCs `pp-data`, `pp-roster`, `pp-dotnet-pg-1` (x2) and `devtenant-out` (x2) are on the same Ceph pool as the house |
| Flux | **Shared, full trust.** Same GitRepository `flux-system`, same root `cluster-apps`, home age key, `cluster-secrets` substitution (`${SECRET_DOMAIN}` 19x in the lab manifests), no tenant SA |
| Ingress / DNS | **Shared.** The lab HTTPRoutes use `envoy-internal` (house gateway) and a hostname under the house domain. external-dns/k8s-gateway are shared |
| Secrets | **Partly isolated.** Per-namespace SecretStores on **separate 1Password vaults**, but through the house `onepassword-connect` server. The connect token comes from the house `ClusterSecretStore` |
| Network | **Isolated in-cluster only:** CNP `default-deny` plus allow rules in every lab namespace, and PSA `restricted` (except `pp-ci`: privileged). There are no lab-specific cluster-wide CNPs (the only CCNPs are for mypka and the printer subnet). **Not on the LAB VLAN:** the VLAN, its zone and the node link exist, but no pod uses them (see O7) |
| Admission | `devtenant` has its own VAP (`ops-token-guard`). There are no lab VAPs |

Conclusion: the lab and the house share their blast radius on compute, storage, Flux trust and ingress. The separation is
NetworkPolicy plus 1Password vault scope.

## 3. What `vdhinfra-opslog` is

A **worktree of vdhinfra**, detached on `origin/main`. It is not a separate repo. Since 2026-12-06 it is the only workstation write route for
`ops/changes.jsonl` and `ops/incidents.jsonl` (`hack/ops/opslog.sh` -> `opslog.py`):
- fetch before id allocation;
- an append-only rebuild on top of origin/main;
- gitleaks on the new lines, then the pre-push hooks;
- push as "Atlas ops-log";
- an offline queue made of local commits.

The reason was the id collision of chg-2026-12-06-001. Moving the log to its own repo (option 3) means repointing this route. It does not create a repo.

## 4. What our absolutes demand of an executable plan

Every step must say how it meets each line below. A step that cannot is not executable.

1. **AGR-073:** client data never reaches a cloud model, and no client name ever appears in the repo. The cloud project's repo and its history
   contain no lab, devtenant or evidence material. The client-term list never leaves the Mac, so the client check runs
   at Atlas's local merge, never in GitHub CI.
2. **No secrets or SOPS within reach of the cloud project.** Its token or app has no `workflows` permission, no
   admin and no Actions secrets. PR workflows run on `pull_request`, never on `pull_request_target`.
3. **Public repo: the gates run on every push** (client, family, gitleaks, pin guard), and never with `--no-verify`. A new repo gets the
   same hooks installed before its first push.
4. **Flux deploys only from `main`.** A second source is pinned by commit, as with cluster-wires, with its own G1–G6
   guard.
5. **Production changes need a canary and an automatic rollback.** A network interruption runs only 01:00–06:00. A Flux path move is
   a production change. Removing an `install.yaml` prunes with `deletionPolicy: WaitForTermination`, which **deletes
   PVCs and CNPG clusters**. Moving an app therefore first needs an orphan label (extend the `notin (mypka)`
   selector), a Ceph snapshot or VolSync run, and an adopt-then-remove order.
6. **No `rm`** in any Bash call (AGR-121). Deletions go in a reviewed script under `hack/ops/`.
7. **An Argus verdict exists before dispatch** of any medium or high step.
8. **Evidence is write-once:** unique names, and nothing is overwritten during a migration.
9. **Irreversible deletion** needs the owner's own confirmation, never a relay. That covers a repo, history rewrites, and branches or worktrees with unique work.
10. **A cloud project works only via PR.** That needs:
    - a GitHub ruleset on `main`: PR required, with a bypass list for the existing bots;
    - CODEOWNERS that require the owner's review;
    - a required `path-allowlist` check that fails a PR from the cloud identity outside its paths;
    - a merge by Atlas, who runs the local hooks.

    Never in reach: `**/*.sops.yaml`, `.sops.yaml`, `kubernetes/main/{cluster,talos,bootstrap}/**`, `flux-system`,
    `security`, `network`, the lab, `mypka`, `family*`, `ha-zones`, `**/externalsecret*.yaml`, RBAC/CNP,
    `.github/**`, `.claude/**`, `CLAUDE.md`, `hack/git-hooks/**`, `hack/ops/**`, `ops/**`, `.renovaterc.json5`,
    and the owner register (never linked).
11. **Credentials** (a deploy key, a GitHub App, tokens) are created only after the owner's direct yes or a pka-approve signature.

## 5. Validation the plan must carry

- **Cloud guardrails:**
  - A test PR from the cloud identity that touches `ops/` fails `path-allowlist`.
  - A test PR that edits `.github/` is refused at push.
  - Direct pushes by the bots still pass (ruleset bypass read back).
- **Lab move:** before and after, `kubectl get pvc,cluster -n <lab ns>` shows the same UIDs. `flux get ks` shows the new owner, and the old Kustomization is gone with its objects
  orphaned, not deleted.
- **House canary:** HA `/api/` 200, z2m online, and postgres16 healthy throughout.
- **Ops-log move:** `opslog.sh change new` round-trips to the new repo. An offline queue flushes. vdhinfra `main` receives 0 ops commits over 7 days.
- **AGR-073:** a client-term scan over the full history of any repo the cloud project can read returns 0 hits.

## Appendix (for the planner): options with risk and work

| Option | Production risk | Work | What breaks | Advice |
|---|---|---|---|---|
| **0. New private `home-os` repo** for the cloud project (designs, HA packages as code, specs). Atlas or ha carry changes into vdhinfra/HA | None | 0.5 d plus guardrails 1 d | Nothing existing | **First.** Meets O11 and AGR-073 at once. The cloud never writes infra |
| **3. Ops log + evidence + health reports to a private `vdhinfra-ops` repo** (GitHub private, not the forge: the log must stay writable while the cluster is down) | Low (Flux does not read `ops/`) | 2 d | `opslog.py` target, `ops/ops` paths, the pin-guard trigger `ops/ops`, posture-scan inputs, cluster-health-bot push target, evidence paths cited in runbooks and comments. Old evidence stays in public history (no rewrite) | **Second** |
| **1. Lab out of vdhinfra:** second Flux source on the forge, commit-pinned, tenant SA, no SOPS or `cluster-secrets`. The boundary (ns, quota, CNP, SecretStore) stays in vdhinfra, as with mypka | Medium (prune deletes PVCs and CNPG unless orphaned first, see 4.5) | 2–3 d | S0.1 wake path check (8 hard-coded `kubernetes/main/...` paths), the wake runbook, pin guard generalised to 2 sources, Renovate `forgejo-ssh` skip, the 19 `${SECRET_DOMAIN}` uses | **Third, only if the lab is not retired.** Passkey Point is asleep and moving to the client's own infrastructure. If that move is near, retire it rather than migrate it (owner's choice) |
| **2. New clean house repo, vdhinfra becomes the lab** | **High:** the FluxInstance sync URL changes for every house object, and one render diff prunes production | 4–6 d | Everything path- or repo-bound: just, hooks, opslog, bots, Renovate, CI, runbooks, CMDB, memory | **Not recommended.** Option 0 gives the clean surface without moving production |

Order: part A hygiene, then **0** plus the guardrails, then **3**, then **1** (or retire), with O5/O6/O7 done in parallel by platform.
