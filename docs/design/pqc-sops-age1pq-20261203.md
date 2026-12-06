# PQC items 1+2: SOPS to hybrid ML-KEM age recipients, and classically encrypted secrets in public history

- Change: chg-2026-12-03-004 (tsk-2026-12-03-977), items 1 and 2. Author: k8s-engineer (Heph). Written 2026-12-03 (UTC 17:53 measurement).
- Status: analysis and plan only. No key created, no cluster write, no repo file changed except this note and evidence.
- Evidence: `ops/evidence/chg-2026-12-03-004/04-sops-inventory-vdhinfra-*.json`, `05-sops-inventory-home-infra-*.json`, `06-support-matrix-*.txt`, `07-term-check-*.txt` (01–03 belong to the other items).
- No secret values anywhere in this note. Key names, paths, counts and dates only. Nothing was decrypted.

## 0. Summary

1. **No upgrade is needed.** Every consumer already vendors sops >= 3.12.0 and filippo.io/age 1.3.1. That covers the live kustomize-controller v1.9.6, talhelper 3.1.17, the sops 3.13.3 CLI and the airmax-backup image's sops 3.13.1. sops 3.12.0 is the first release that parses `age1pq1…` recipients and `AGE-SECRET-KEY-PQ-1…` identities.
2. **Both public repos use the same single X25519 recipient (`age1dfs2z6es…`).** In vdhinfra, 30 SOPS YAML files appear in public history (25 still on main), plus 2 binary airOS configs with 165 nightly versions each on branch `airmax-backups`. home-infra has 8 real SOPS files and 6 Jinja templates; the templates hold placeholders only.
3. **The X25519 private key is in public history, encrypted to itself** (`bootstrap/sops-age.sops.yaml`). Breaking that one recipient opens every file in both repos. Adding PQ recipients protects only new ciphertext. **What is already public stays X25519-only forever. Item 2 (rotating the values) is the real fix.**
4. **Ordering trap:** `sops updatekeys` re-wraps the **same data key**. If you then edit a value in place, the new value is encrypted under a data key that the historic X25519 ciphertext already reveals. Use `sops rotate` (new data key) when you drop X25519, and rotate credentials only **after** that.

## A. Support matrix

| Consumer | Version (measured) | Vendored sops / age | age1pq? | Action |
|---|---|---|---|---|
| kustomize-controller (live) | v1.9.6 | sops v3.13.2 / age v1.3.1 | yes. `.agekey` entries go through `ParsedIdentities.Import`, then `parseIdentity`, which accepts `AGE-SECRET-KEY-PQ-1`. Multi-line `age.agekey` is supported. | none |
| sops CLI (mise, main) | 3.13.3 | age v1.3.1 | yes | none |
| age CLI (mise) | 1.3.1 | n/a | yes (`age-keygen -pq`, present since v1.3.0) | none (Larry measured 1.3.2 OK) |
| talhelper (mise, main) | 3.1.17 | sops v3.13.3 | yes. The old branch pin 3.1.12 uses sops v3.13.1, also yes. | none |
| airmax-backup CronJob | image `cluster-health:sha-db446bf` | sops v3.13.1 | yes | **recipient hard-coded** in `cronjob.yaml:102`, must be edited |
| hack/family-ai/lib.sh (bundle/import) | local sops | follows `.sops.yaml` | yes | none (follows rules) |
| bootstrap `mod.just` (`sops -d sops-age… \| kubectl apply`) | local sops | | yes | none |
| DR scripts and runbook (`hack/disaster-recovery/`, `docs/runbooks/disaster-recovery.md`) | | | | doc update: two keys; PQ identity is longer; QR still fits |
| `.gitleaks.toml:19` allowlist, `CLAUDE.md:70` | | | | add the age1pq recipient |
| Renovate (`ignorePaths **/*.sops.*`), GitHub workflows, external-secrets, Talos nodes | | | no sops role | none |

Minimum versions: sops >= 3.12.0 (CLI or library), filippo.io/age >= 1.3.0, and a kustomize-controller release that vendors sops >= 3.12.0 (v1.9.6 vendors 3.13.2). 147 of 149 Flux Kustomizations decrypt with `sops-age`. That Secret is bootstrap-applied (not Flux-managed) and has the single key `age.agekey`.

## B. Plan: canary, then updatekeys, then drop X25519

Gate: tests (AGR-109). The **only** human step is creating the key: step B1 needs Sander's direct yes or a pka-approve signature. Each step logs one change-log line.

**B0. Snapshot (no secret output).**
- `cp config/age.key config/age.key.pre-pqc-<ts>` (mode 600).
- Record `git rev-parse origin/main`. Every current `.sops.yaml` in history stays the rollback source.
- Readback: `sops -d <each of the 25 files> >/dev/null` with the X25519 key gives exit 0 for 25 of 25. This is the baseline.

**B1. Key (needs approval).**
- Run `age-keygen -pq -o config/age-pq.key` on the machine that already holds `config/age.key`. Mode 600.
- Store the identity in a **new** 1Password item, e.g. `sops-age-pq vdhinfra`. Do not overwrite the X25519 item.
- Make an offline copy next to the existing one (DR runbook §C.2).
- The public recipient (`age1pq1…`, about 2 KB) is the only part that goes into git.

**B2. Workstation keyring.**
- `config/age.key` becomes two lines: the X25519 identity, then the PQ identity.
- Readback: the B0 baseline still gives 25 of 25.

**B3. Cluster keyring (core, Flux).**
- Run `sops edit kubernetes/main/bootstrap/sops-age.sops.yaml` so that `age.agekey` holds both lines. Re-apply with `just main bootstrap` → `sops -d … | kubectl apply --server-side -f -` (decrypted output goes to a pipe, never to the terminal).
- Readback:
  - The Secret still has the single key `age.agekey`, and a line count of 2, counted in Python without printing.
  - `flux get ks -A --status-selector ready=false` shows 0 items.
  - No `DecryptionFailed` events.
- Auto-rollback: re-apply the pre-B3 Secret from the git revision recorded in B0.

**B4. Flux canary (2 Secrets, ns `observability`, app `pqc-canary`, value = random non-sensitive marker whose sha256 is noted in evidence).**
- `canary-dual.sops.yaml`: encrypted to X25519 **and** PQ.
- `canary-pq.sops.yaml`: encrypted to PQ **only**, via its own creation rule above the others. This proves the PQ path is actually used.
- Post-check:
  - The Kustomization is Ready.
  - Both Secrets exist.
  - The sha256 of each value matches the marker. Compare in Python and print a boolean only.
- Auto-rollback: `git revert` plus a Flux reconcile if the Kustomization is not Ready within 10 min.

**B5. talhelper canary (workstation only, nothing applied).**
- Use a throw-away `talhelper gensecret` bundle, never used by any node. Encrypt it PQ-only into the scratchpad.
- Run `talhelper genconfig -s <that file>` against a copy of `talconfig.yaml` with output to the scratchpad. Expect exit 0.
- Negative test: the same command with an X25519-only key file must fail.

**B6. Dual phase.**
- `.sops.yaml`: every rule gets [X25519, PQ].
- airmax `cronjob.yaml`: `SOPS_AGE_RECIPIENTS="<x25519>,<pq>"`.
- Add the PQ recipient to `.gitleaks.toml`.
- Run `sops updatekeys -y` on all 25 files.
- Post-check:
  - With a **PQ-only** key file, 25 of 25 files give `sops -d >/dev/null` exit 0.
  - Flux shows 0 not-Ready.
  - The next airmax commit carries both recipients (check by recipient prefix).

Keep this phase short. Rotate no credentials in it.

**B7. Drop X25519.**
- `.sops.yaml` keeps the PQ recipient only. The airmax recipient becomes PQ only.
- On every file, run `sops rotate -i --rm-age <x25519>`. This gives a **new data key** and removes the X25519 recipient.
- Post-check:
  - With the PQ-only key file, 25 of 25 files decrypt (exit 0).
  - With the X25519-only key file, **25 of 25 files fail**. This proves new commits carry no classical stanza.
  - Flux shows 0 not-Ready.
  - airmax: the next night's file carries an `age1pq1` recipient only.
- Rollback: `git revert` of the B7 commit. The X25519 identity is still in both keyrings, so the old ciphertext still decrypts.

**B8. Retire.** After 14 days green, plus one DR drill that decrypts with the **offline PQ copy only**:
- remove the X25519 line from `sops-age` and from `config/age.key`;
- keep the X25519 identity offline, because it is needed to read history;
- update `CLAUDE.md` and the DR runbook.

Then start item 2 (section C) in rank order.

**Where the new private key lives:**
1. `flux-system/sops-age` → `age.agekey`, as the second line (B3);
2. a new 1Password item (B1);
3. `~/Code/homelab-migration/config/age.key`, as the second line (B2), with `config/age-pq.key` kept as the single-key file for the PQ-only tests;
4. offline copies.

## C. Item 2: classically encrypted secrets in public history

Common facts:
- Every file below uses the recipient `age1dfs2z6es…`.
- 0 PGP stanzas.
- 0 non-`ENC[` values in secret fields.
- No plaintext airOS `.cfg` anywhere in public history.
- "Alive" means present on `main` today.

Rank = lifetime × impact. "Dead" means the credential no longer works and needs no rotation, **provided the check in the last column passes**.

| # | Repo / file (alive?) | Kind; key names | Rotation | Window |
|---|---|---|---|---|
| 1 | vdhinfra `bootstrap/sops-age.sops.yaml` (alive, since 2026-03-16) | the SOPS X25519 identity itself; `age.agekey`. Opens **both repos** | this programme (B1–B8). The old key is burned for new ciphertext. | none |
| 2 | vdhinfra `talos/talsecret.sops.yaml` (alive, since 2026-03-14) | Talos machine secrets: `certs.{os,k8s,etcd,k8saggregator}.{crt,key}`, `certs.k8sserviceaccount.key`, `cluster.id/secret`, `secrets.bootstraptoken`, `secrets.secretboxencryptionsecret`, `trustdinfo.token`. CA valid to 2036-03-10 | `talosctl rotate-ca` covers the OS and k8s CAs. Separate manual procedures are needed for the etcd CA, the SA key (invalidates SA tokens), the secretbox key (add new → re-encrypt Secrets → remove old), and the bootstrap/trustd tokens. Write the new values into the PQ-only talsecret afterwards. | **maintenance plan**: cluster-wide; etcd snapshot + VolSync first; worker canary |
| 3 | both: `security/external-secrets/app/secret.sops.yaml` (vdhinfra alive since 2026-03-14; home-infra 2024-11-20) | 1Password Connect `1password-credentials.json`, `token`. Gives access to every runtime secret | new Connect credentials and token, then revoke **all** older Connect tokens. This covers home-infra too, which may be the same server. | none (ESO caches); minutes of refresh lag |
| 4 | both: cert-manager `issuers/secret.sops.yaml` (alive); vdhinfra `external-dns-cloudflare-internal` (alive); `external-dns/app/secret.sops.yaml` (gone 2026-05-20; home-infra 2024) | Cloudflare API tokens; `api-token`. DNS edit lets someone issue certificates and hijack names. | new scoped tokens, then revoke every pre-programme token | none |
| 5 | vdhinfra `family-ai/huiswerk-refresh/…/huiswerk-mini-export.sops.yaml` (alive) | SSH private key + `known_hosts`; `key`, `known_hosts` | new key pair; swap `authorized_keys` on the Mini | none |
| 6 | vdhinfra `mypka/boundary/…/cluster-wires-pull-v8.sops.yaml` (alive) | registry pull credential; `.dockerconfigjson` | new forge token, revoke v8 | none |
| 7 | vdhinfra `observability/network-ups-tools/app/secret.sops.yaml` (alive) | NUT users; `upsd.users` (can issue UPS commands) | new passwords | none (NUT restart in seconds) |
| 8 | vdhinfra ntfy: `app/secret` (`NTFY_AUTH_USERS`, `NTFY_AUTH_TOKENS`), `phone-token`, `pka-alert-token` (`token`, `topic`, `url`), `clients/alertmanager-token`, `clients-family-ai/gezinsdienst-token` (`token`, `url`) (all alive) | notification credentials and topics | new tokens; phone app re-login | none |
| 9 | vdhinfra kube-prometheus-stack: `alertmanager-ntfy` (7 URL/topic keys), `alertmanager-cards` (`token`), `alertmanager-ha-webhook` (`url`, an unauthenticated HA webhook id) (alive) | alert routing secrets | new webhook id in HA, new tokens | none |
| 10 | vdhinfra branch `airmax-backups`: `configs/airmax/vdhptp0{1,2}.cfg.sops` (2 × 165 versions, 2026-06-20 → today, still nightly) | full airOS `system.cfg` (binary): admin credential, PtP wireless key, SNMP | new PtP key + admin password on both ends | **01:00–06:00** if the PtP carries LAN/internet |
| 11 | vdhinfra family-ai **data**: `hermes/profiel-{1,2,3,4,test,test-kind}/bundle.sops.yaml` (`bundle.tar.gz`, `.sha256`), `gezinsdienst/app/config.sops.yaml` (`config.json`), `kennisdienst/…/collectie-*.sops.yaml` (320 data keys, names withheld) (alive) | personal/profile data, possibly with embedded API keys | rotate any embedded credential. The data itself **cannot be rotated**. Owner decision: accept, or keep such content out of public git from now on. | none |
| 12 | both: `cluster/cluster-secrets.sops.yaml` (alive; home-infra 2024) | identifiers, not credentials: `SECRET_DOMAIN`, `SECRET_ACME_EMAIL`, `SECRET_CLOUDFLARE_TUNNEL_ID` | none | n/a |
| 13 | both: `network/cloudflared/app/secret.sops.yaml` (vdhinfra gone 2026-10-06, tunnel decommissioned; home-infra 2024) | tunnel `credentials.json`, `TUNNEL_ID` | dead **if** the tunnel is deleted in Cloudflare; check, else delete it | none |
| 14 | vdhinfra `observability/unpoller/app/secrets.sops.yaml` (gone 2026-05-13) | UniFi local account `UP_UNIFI_DEFAULT_USER/PASS` | dead **if** that UniFi account no longer exists; check (GET), else delete it | none |
| 15 | both: `flux-system/webhooks/app/github/secret.sops.yaml` (vdhinfra gone 2026-10-06; home-infra 2024) | webhook HMAC `token` | dead if the GitHub webhook is removed; check | none |
| 16 | vdhinfra `lab-passkey/passkey-point/app/mock-idp.sops.yaml` (gone 2026-10-06) | mock IdP test key pair `PP_MOCK_IDP_PRIVATE_KEY/PUBLIC_KEY` | dead if nothing trusts that public key; check | none |
| 17 | home-infra `kubernetes/bootstrap/talos/talsecret.sops.yaml` (2024-11-20) | Talos machine secrets of the **previous** cluster | the live cluster's kube and Talos CAs both date from 2026-03-13, so this is dead **if** no node still runs the 2024 cluster; check | none |

Not credentials: the six home-infra `bootstrap/templates/**/*.sops.yaml.j2` files (placeholders only, 0 literal values) and `.sops.yaml` itself. `family-ai/studiecoach/app/code.sops.yaml` exists only locally and was never pushed.

Counts:
- vdhinfra public history: 30 SOPS YAML files, 25 alive, plus 2 binary airmax files × 165 versions.
- home-infra (all refs, including PR refs): 8 real SOPS files plus 6 templates.
- Alive and needing rotation: ranks 1–11.
- Possibly dead: ranks 13–17, each needing one read-only check.

## D. Open points for Atlas / Sander

1. Key creation (B1) needs Sander's direct yes or a pka-approve signature.
2. Rank 2 (Talos CA and secrets) needs its own maintenance plan and change.
3. Rank 11 is the owner's own data in public history: a decision, not a rotation.
4. home-infra is public, unused since 2026-04-01 (last commit on main), and holds the same key's ciphertext. Option: make it private or archive it. This reduces future copies but cannot undo existing ones.
