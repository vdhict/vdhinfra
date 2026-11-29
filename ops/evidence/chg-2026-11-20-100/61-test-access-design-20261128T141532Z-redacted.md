# 61 Design: standing team test access to the family chat (tsk-2026-11-28-202), 2026-11-28T14:15:32Z

DESIGN ONLY. Nothing was created, changed or restarted. Inputs: origin/main e684af58 and read-only measurements
taken 2026-11-28T14:09Z..14:15Z (OWUI sqlite mode=ro, kennisdienst /gezond, gezinsdienst config counted in-pod,
headscale node/user counts, curl/nc probes from vdhmini01). Counts and config only: no names, usernames, emails,
chat content or secret values. Steps that CREATE an account, identity, credential or token are marked **[YES]**:
they need the owner's explicit yes and are not done here.

## 0. Measured facts the design rests on

| # | Fact (measured) | Consequence |
|---|---|---|
| F1 | Hermes memory lives on the profile's PVC (`/opt/data`: `memories/`, `state.db*`, `sessions/`; seed-once never touches them). One pod = one memory, shared by every OWUI user who can pick that model. | A test account must NEVER be able to pick hermes-agent-profiel-1/-2/-3. Isolation = separate Hermes pod + PVC + group, not a separate OWUI user alone. |
| F2 | OWUI groups: owui-profiel-1 (1 member), -2 (0), -3 (1), -4 (1), owui-keuken (0). Access grants: each `hermes-agent-profiel-N` readable by group `owui-profiel-N` only. OWUI `memory` table 0 rows (ENABLE_MEMORIES=false). API keys 0 rows, ENABLE_API_KEYS=false. OWUI knowledge rows 0. | Model visibility is per group; no OWUI-side memory; headless tests must use a real login session (no API key). |
| F3 | OIDC: Authelia client `open-webui` policy one_factor for lldap `gezin`/`owui-keuken`, two_factor for `admins`; OWUI `OAUTH_ALLOWED_ROLES=gezin,admins,owui-keuken`, group sync from the `groups` claim, `ENABLE_OAUTH_GROUP_CREATION=false`. lldap `gezin` grants nothing else in kubernetes/ (only the open-webui policy). | Test user = lldap `gezin` + exactly one test group; the OWUI group must exist before first login. |
| F4 | Hard-coded group/model lists: owui_bijlagen `GROUPS={owui-profiel-1..4}` (overlay file `service--owui_bijlagen--__init__.py`); maak_document `TOEGESTANE_GROEPEN=(owui-profiel-1,-2,-3)` (stored function, L52/L560); gezin_voortgang `TEKST` keyed by `hermes-agent-profiel-1..4`. | Without a code change a new test group gets no attachment pipeline, no document button, default status text. These are the only code differences. |
| F5 | OWUI connection list (DB config, persistent) has 5 entries: hermes-profiel-1/2/3, api.bluejungle.net, hermes-profiel-4 (env still lists 4). | Test connections are appended at positions 5 and 6; positions 0..4 must stay byte-identical. |
| F6 | profiel-4 = owner's test profile: no kennis, no gezin, no actionIds, empty system prompt, 2Gi PVC, no VolSync; its memory is the owner's test history. | Not a fit: it differs from the family profiles and the team would share the owner's test memory. New profiles instead. |
| F7 | kennisdienst collections (units): a family member 2756, lesstof-profiel-2 1537, lesstof-profiel-3 1537, huiswerk-profiel-2 11, huiswerk-profiel-3 11 (all with /prive extras). Access = per-token collection list in `KENNIS_TOEGANG`. | Child test reads lesstof via its own token; real homework (huiswerk, /prive, school data) stays out. |
| F8 | gezinsdienst subjects: 2, both `modus=test, signaal=false, gedrag=true`, token_env; parents page and test ntfy topic configured. | A child-test subject with the same flags is an exact mirror; it appears on the parents page/ladder marked as a third subject. |
| F9 | Profiles 2/3: provider family-cloud (cloud route to api.anthropic.com with the shared spend ledger), plugins gezin, huiswerk, lesstof, model-providers. Profile 1: custom (Studio), plugins kennis, model-providers, webeerlijk. | Cloud on the child test = money: owner decision. |

## 1. Objects to create

Naming: no person, no family name. Accounts `teamtest-v` (adult) and `teamtest-k` (child rules); display names
"Teamtest volwassen" / "Teamtest kind"; emails under the reserved TLD `.invalid` (pattern proven by the K7 and
acceptatie runs). Two accounts, not one account in two groups: maak_document, owui_bijlagen and OWUI permissions are
decided by the USER's groups, so a dual-group account measures the union, not what a child account sees.

### 1a. lldap (via a script like hack/ops/chg-2026-11-13-004-lldap-group.py, modes dry|apply|verify|rollback)
| Object | Members | Marker |
|---|---|---|
| group `owui-profiel-test` | teamtest-v only | config (no identity) |
| group `owui-profiel-test-kind` | teamtest-k only | config (no identity) |
| user `teamtest-v`, groups `gezin` + `owui-profiel-test` | - | **[YES] creates identity + password** |
| user `teamtest-k`, groups `gezin` + `owui-profiel-test-kind` | - | **[YES] creates identity + password** |
Never in `admins`, `owui-profiel-1..4`, `owui-keuken`, the gezinsdienst parents group, `vikunja`, `teamregie`.
No headscale user and no change to `group:gezin` in policy.hujson (see §5).

### 1b. Open WebUI (in-pod script, pattern hack/ops/chg-2026-11-13-004-owui-in-pod.py; spec piped, keys never in argv/output)
| Object | Value |
|---|---|
| group `owui-profiel-test` | permissions copied from owui-profiel-1 |
| group `owui-profiel-test-kind` | permissions copied from owui-profiel-3 |
| connection 5 | `http://hermes-profiel-test:8642/v1`, key = Secret family-ai-hermes-profiel-test-gateway |
| connection 6 | `http://hermes-profiel-test-kind:8642/v1`, key = Secret family-ai-hermes-profiel-test-kind-gateway |
| model `hermes-agent-profiel-test` | meta+params copied from hermes-agent-profiel-1: same system prompt (DOCUMENTEN block), capabilities {vision, file_upload}, actionIds [maak_document], filterIds [gezin_voortgang]; name "Testprofiel team" |
| model `hermes-agent-profiel-test-kind` | meta+params copied from hermes-agent-profiel-3; name "Testprofiel kind" |
| access grants | model test -> group owui-profiel-test (read); model test-kind -> group owui-profiel-test-kind (read). Nothing else. |
| function maak_document | Mack's new source with `TOEGESTANE_GROEPEN` + the two test groups (new sha, update with rollback sha as in 11-13-004) |
| function gezin_voortgang | Mack's new source with `TEKST` for the two test model ids (copy of -1 and -3 texts) |
The OWUI user rows themselves are created by the first OIDC login (§4 step 9) and are part of the [YES] above.

### 1c. Cluster (Git, Flux; family-ai namespace)
| Path (new or edited) | Content |
|---|---|
| `hermes/profiel-test/` (new) | overlay `nameSuffix: -test`, instance `hermes-profiel-test`; = profiel-1 overlay: bundle = profiel-1 bundle re-encrypted (same SOUL, config, plugins kennis/model-providers/webeerlijk), KENNIS_URL, `API_SERVER_MODEL_NAME=hermes-agent-profiel-test`, `FIRECRAWL_API_KEY=profiel-test`; PVC hermes-profiel-data-test 2Gi rook-ceph-block; no VolSync |
| `hermes/profiel-test-kind/` (new) | overlay `-test-kind`; = profiel-3 overlay minus cloud: bundle = profiel-3 bundle re-encrypted (same SOUL, plugins gezin/huiswerk/lesstof/model-providers), KENNIS_URL, GEZIN_URL kept, `API_SERVER_MODEL_NAME=hermes-agent-profiel-test-kind`, `FIRECRAWL_API_KEY=profiel-test-kind`; NO CLOUD_API_KEY, no cloud-spend mounts/init, no HERMES_IMAGE pin, no cloud CNP; PVC hermes-profiel-data-test-kind 2Gi; no VolSync |
| `hermes/profiel-test*/externalsecret.yaml` | MODEL_API_KEY from the existing 1Password item (reuse, as profiel-4); **[YES]** generated (ESO Password, refreshInterval 0): API_SERVER_KEY x2, KENNIS_TOKEN x2, GEZIN_TOKEN x1 |
| `hermes/kustomization.yaml` | + ./profiel-test, ./profiel-test-kind |
| `kennisdienst/app/deployment.yaml` | `KENNIS_TOEGANG` + `"KENNIS_TOKEN_PROFIEL_TEST": ["a family member"]`, `"KENNIS_TOKEN_PROFIEL_TEST_KIND": ["huiswerk-profiel-test-kind", "lesstof-profiel-3"]`; mount huiswerk-leeg at `/kennis/collecties/huiswerk-profiel-test-kind` (placeholder, 1 unit, no /prive dir) |
| `kennisdienst/app/externalsecret.yaml` | the two KENNIS test tokens, from the SAME generated Secrets as the Hermes side (one source, no 1Password) |
| `gezinsdienst/app/config.sops.yaml` | + subject `test-kind` (`modus test, signaal false, gedrag true`, token_env GEZIN_TOKEN_TEST_KIND), naam neutral ("Teamtest"); NOT in eigen_pagina; gezinsdienst env + the token |
| `network-policies/app/kennisdienst.yaml`, `gezinsdienst.yaml` | add instance hermes-profiel-test(-kind) (kennis: both; gezin: test-kind only) + matching egress CNPs `hermes-profiel-test-kennis`, `-test-kind-kennis` |
| `network-policies/app/hermes.yaml` | no change (selects app.kubernetes.io/name=hermes); comment update only |
| `web/app/files/squid.conf` + web_extract caller map | ports 3135 profiel-test, 3136 profiel-test-kind, same rules as profiel-1 / profiel-3 |
| `open-webui/app/bijlagen/files/service--owui_bijlagen--__init__.py` | `GROUPS` + the two test groups; overlay-sha256.json + check.py updated (Mack's source) |
| `open-webui/app/deployment.yaml` | `OPENAI_API_BASE_URLS` env aligned to the DB list (7 entries) - cosmetic, DB config wins |

## 2. How the OIDC group claim maps
`teamtest-v` logs in at chat -> Authelia (one_factor via lldap `gezin`) -> ID token `groups=[gezin, owui-profiel-test]`
-> OWUI role `user` (gezin in OAUTH_ALLOWED_ROLES, not admins) -> group sync keeps only existing OWUI groups ->
member of `owui-profiel-test` only -> model list = `hermes-agent-profiel-test` -> connection 5 -> hermes-profiel-test
-> PVC hermes-profiel-data-test. Same chain for `teamtest-k` -> owui-profiel-test-kind -> hermes-agent-profiel-test-kind
-> hermes-profiel-test-kind -> PVC hermes-profiel-data-test-kind, kennis token -> {huiswerk placeholder, lesstof-profiel-3},
gezin token -> subject test-kind. `gezin` has no OWUI group (no grant), so it adds no model.

## 3. Differences from the real profiles (complete list)
Adult test vs profiel-1: own empty memory/PVC (2Gi, no VolSync); own gateway key, kennis token, squid port; group list
in owui_bijlagen/maak_document/gezin_voortgang extended (code); model name; everything else copied (SOUL, config,
plugins, Studio model FAMILY_LLM_MODEL and MODEL_API_KEY, system prompt, capabilities, action, filter, OWUI perms).
Child test vs profiel-2/3:
1. Cloud route OFF: no CLOUD_API_KEY -> every turn Studio (route rule cloud_off). Family p2/p3 send some turns to the
   cloud (ev 47). Turning it on = money and a third consumer of the shared spend ledger: **owner decision**, then +
   HERMES_IMAGE pin, cloud-spend mounts/init, CNP to api.anthropic.com.
2. Homework: placeholder collection only (1 unit); no real school data, no huiswerk-refresh wiring.
3. Lesson material: lesstof-profiel-3 (1537 units, same as -2), read-only through its own token.
4. gezinsdienst: own subject with the children's flags (test/false/true); its ladder counts and week summary appear on
   the parents' page as an extra subject. Owner to accept, or set `gedrag:false` (then the ladder is not tested).
5. Own empty memory/PVC, no VolSync; own gateway/kennis/gezin tokens and squid port; code group lists extended.
Not mirrored on purpose: owui-keuken/"gezin" model, profiel-4.

## 4. Steps in order (tests are the gate; canary + automatic rollback per step)
| # | Step | Canary / post-check | Rollback |
|---|---|---|---|
| 1 | Snapshot: VolSync manual trigger open-webui-data + hermes-profiel-data-1..3; in-pod `sqlite3 .backup` copy of webui.db to the data PVC | both snapshots complete, sizes logged | - |
| 2 | Mack: code for F4 (maak_document, gezin_voortgang, owui_bijlagen GROUPS), new shas, eval on scratch OWUI | Mack's tests green | - |
| 3 | **[YES]** Git: §1c minus OWUI overlay (Hermes test overlays, generated Secrets, kennis/gezin entries, CNPs, squid) - creates 5 tokens | flux-local render; both test pods Ready; kennisdienst /gezond: 5 old collections at the same unit counts + new placeholder; gezinsdienst: 3 subjects, old 2 unchanged; family /health 200 on .241 and .253 | git revert + Flux (test PVCs: prune disabled, removed by a reviewed script, team data only) |
| 4 | Git: owui_bijlagen overlay GROUPS (OWUI restart, ~1-2 min family outage, outside 23:00-07:00 by choice) | check.py overlay sha; /health 200 both gateways; family model rows 1-4 meta/params sha unchanged | git revert + Flux |
| 5 | In-pod OWUI script dry -> apply -> verify: groups, connections 5/6, models, grants, function updates | positions 0..4 byte-identical; grants exactly 2 new; family models' actionIds/filterIds unchanged | script `rollback` mode (prior art 11-13-004) + webui.db backup |
| 6 | lldap groups (dry/apply/verify) | groups exist, 0 members | rollback mode |
| 7 | **[YES]** lldap users + passwords (generated in-cluster, never printed) | each user in exactly {gezin, own test group}; not in any family group | delete users (rollback mode) |
| 8 | **[YES]** credential placement for Mack (§6, Argus picks) | Mack reads without prompt; nobody else's path changes | revoke/rotate |
| 9 | **[YES]** first OIDC login per account (creates the OWUI user rows), from the Mini via envoy-gezin (§5) | role user; groups == [own test group]; model list == own test model only; a request naming hermes-agent-profiel-1/-2/-3 refused | delete OWUI user + lldap user |
| 10 | Isolation proof run (§7) | all PASS | stop, delete test users, incident |
| 11 | One change-log line per step (written by the step) | - | - |

## 5. Network path (measured 2026-11-28T14:12Z from vdhmini01)
- LAN: chat/auth resolve to 172.16.2.241 (envoy-internal). Public DoH: chat and auth NXDOMAIN (Status 3); only the
  headscale host has a public A record. No Cloudflare tunnel serves chat/auth (the one cloudflared serves the
  cursus-gast host only); no envoy-external route; HTTPRoutes for chat/auth exist only on envoy-internal and envoy-gezin.
- From outside, the ONLY path is the headscale tailnet: headscale `group:gezin` -> grant `gezin-chat` 172.16.2.253/32
  tcp:443 -> in-cluster subnet router (tag:gezinrouter, 1 approved route) -> Gateway envoy-gezin (listeners chat+auth
  only); tailnet DNS via headscale extra_records chat/auth -> .253.
- Who uses it today: headscale has 4 users (3 neutral gezinN) but 5 nodes: tag:agenthost, tag:canary, tag:gezinrouter,
  tag:rekenkracht and ONE untagged node (node id 1, the owner's laptop, offline). **0 family devices are enrolled, so in
  practice no family member reaches the chat from outside today.**
- envoy-gezin from the Mini over LAN (`--resolve` to .253): /health 200, /api/v1/auths/signin 403, /api/v1/auths/ldap
  403, /api/files/* 404, auth /api/health 200, other SNI (lldap, hass) no TLS (000). Via .241 signin is not blocked.
  So the Mini CAN test exactly the HTTP surface a tailnet user gets (OIDC-only login, local-auth blocked), by pinning
  chat+auth to .253 (curl `--resolve`, Playwright/Chromium `--host-resolver-rules`).
- The tailnet leg itself (headscale ACL, subnet route, MagicDNS extra_records) CANNOT be tested from the Mini: the Mini
  is on the tailnet as tag:agenthost, which is destination-only and has no grant to gezin-chat. Options, each needs
  Argus (headscale policy is a shared resource) and is not required for the use-case tests:
  (a) **[YES]** an in-cluster userspace probe node `tag:gezinprobe` (pre-auth key, like headscale-canary) + grant
      src tag:gezinprobe -> gezin-chat tcp:443: tests ACL + route + DNS, never a source for anything else;
  (b) **[YES]** a headscale user `teamtest` in group:gezin with a second userspace tailscaled on the Mini.
  The WAN leg (mobile network -> public headscale/DERP/NAT) needs a device off the LAN; not testable from the Mini.

## 6. Where the test credentials live (AGR-003: Mack on the Mini, no 1Password prompt) - for Argus
Source of truth in all options: ESO-generated Secrets in family-ai (no 1Password item, as profiel-4's gateway key).
Note: on the Mini, Atlas, Mack and myPKA share uid 501, so any file or token on the Mini is readable by all three.
| Option | What the Mini holds | Risk |
|---|---|---|
| O1 (recommended) | a kubeconfig for a dedicated ServiceAccount `teamtest-reader`: `get` on resourceNames teamtest-login-v / teamtest-login-k only, short-lived token (`kubectl create token --duration`) | small: the two test logins; RBAC bounded; token expiry; uid-501 readers can use it while valid |
| O2 | 0600 file ~/.config/family-ai-teamtest/ with the two passwords | plaintext at rest, in Mini backups, any uid-501 process, no expiry; simplest |
| O3 | login Keychain generic password, ACL to the test runner | not in plaintext backups; locked keychain after reboot breaks headless runs; same uid-501 reach |
| O4 (pair with O1) | only an OWUI session JWT per account (90d, OWUI-only), minted by an in-cluster login Job; password never on the Mini | cannot log into Authelia/lldap; no per-token revoke (expiry, or deactivate the user); login-path tests then run in-cluster |
Rules for any option: never print; Authelia regulation bans after failed logins, so the runner must not retry logins
in a loop; rotation = regenerate the Secret + rerun step 7 readback.

## 7. Proving isolation from profiles 1-3 memory
1. Static (every run, read-only): test Deployments mount only claims hermes-profiel-data-test(-kind); OWUI connections
   5/6 point only at the test Services; grants: test models only to test groups; |members(owui-profiel-1..3) ∩ test
   users| = 0; test users' groups == [own test group]; family model rows unchanged (sha of meta/params).
2. Behavioural (each account): model list has only its own agent; a chat request naming hermes-agent-profiel-1/-2/-3
   is refused (K7 S2 pattern) and creates no request on those pods.
3. Traffic: during the run window, Hermes 1-3 request counts == family turns counted from the OWUI log by group
   (owui-profiel-1..3); Hermes test pods' count == the run's turn count.
4. Marker (Argus to approve, because it scans family files): each run sends a random nonce; an in-pod
   `python3 -I -B` scan prints only the COUNT of nonce hits per PVC: test PVC >= 1, profiles 1-3 == 0. Nothing else is
   read out. Without Argus approval, 1-3 stand alone.
5. gezinsdienst: rows for the 2 family subjects unchanged by the run (counts per subject id only); new rows only on
   test-kind.
Any FAIL: stop, deactivate both test users (OWUI + lldap), incident, report.

## 8. Rendered-screen tests (what this enables)
Playwright (hack/kiosk-verify) on the Mini, chat+auth pinned to .253 (family-outside surface) or .241 (home), phone and
iPad widths: login via "Gezin", normal turn, attachment turn, maak_document Word/PDF and the link actually rendered
(ev 50 bug: content vs output), knowledge/lesson questions, child-rule refusals, gezin signal (test topic only).

— Heph
