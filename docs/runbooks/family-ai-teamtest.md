# Family chat: team test access (chg-2026-11-28-114)

Two team test accounts (`teamtest-v`, `teamtest-k`, `<name>@teamtest.invalid`, no 2FA) with their own Hermes profiles
(`hermes-profiel-test` = profiel-1 shape, `hermes-profiel-test-kind` = profiel-3 shape, cloud OFF), own empty PVCs,
own Open WebUI groups/models. Owner-signed (grant chg-2026-11-28-114.e8e80f69...), Argus C1-C12 + B1-B12.
Evidence: `ops/evidence/chg-2026-11-28-114/`. AGR-109: tests are the gate.

Not built (and why):

- Tailnet test device: needs its own headscale ACL review first (Argus answer 7).
- [TEST] row on the parents' page: Mack's bundle has no gezinsdienst part. gezinsdienst has no subject for the test token, so
  the kid test's `/v1/gebruik|gedrag` POSTs are refused (fail closed).
- Kid-test cloud: OFF as signed. There are four locks: no CLOUD_API_KEY, no ledger mount, workspace_id empty, and no HERMES_IMAGE pin.
  The family ledger is untouched (B3-B6 do not apply).

## Post-push order (each step: canary, then rollback on red)

Windows: an Open WebUI or kennisdienst restart hits the family (B10/C11), so push only outside 23:00-07:00 local.
`E=ops/evidence/chg-2026-11-28-114`, `T=$(date -u +%Y%m%dT%H%M%SZ)`, evidence write-once.

1. **Flux apply (one push).**
   - Ready order: `family-ai-teamtest-tokens` (ESO generates the 5 tokens), `family-ai-kennisdienst` (dependsOn tokens; restarts),
     `family-ai-teamtest-hermes` (2 pods, 2 new PVCs), `lldap-teamtest` (2 passwords), `family-ai-open-webui` (overlay
     0fc621c, restart), `family-ai-web` (squid 3135), `family-ai-network-policies`.
   - Canary with automatic rollback (Argus B10), right after the push:
     `hack/ops/chg-2026-11-28-114-push-canary.sh $E/NN-push-canary-$T.txt --apply-rollback`
     It waits for Flux on origin/main, then checks: baseline 02 (Ready, chat /health, kennis counts, B11 shas), the family
     attachment probe per owui-profiel-1..3, a family kennis query per token, and squid deny on 3131/3133.
     On any red it reverts the chg-112/114 commits one by one in a fresh worktree, pushes, reconciles and reads back.
     Without `--apply-rollback` it prepares the revert and prints the exact push command.
   - Secrets readback, key names only:
     `kubectl -n family-ai get secret family-ai-teamtest-{v,k}-tokens -o json | jq '.items? // [.] | .[].data | keys'`.
2. **lldap.**
   - `hack/ops/chg-2026-11-28-112-lldap-run.sh $E/NN-lldap-$T.txt dry apply-groups apply-users verify`
   - Then `kubectl -n security create job --from=cronjob/teamtest-lldap-setpw teamtest-lldap-setpw-$T`.
     Logs show only "password set".
3. **Open WebUI** (in-pod admin token, 30 min):
   - `: > /tmp/empty-system.txt`
   - `hack/ops/chg-2026-11-28-112-owui-run.sh /tmp/empty-system.txt /tmp/empty-system.txt $E/NN-owui-$T.txt dry apply verify`
   - Test groups/models/connections only. Family models byte-equal before/after (script asserts). Automations only on `owui-profiel-test`.
   - Then the first login (creates the OWUI users, verifies role + exact group, discards the 90 d cookie):
     `kubectl -n security create job --from=cronjob/teamtest-login-check teamtest-login-check-$T`
4. **Isolation proof:**
   `KENNIS_BASE=$E/02-kennis-base-20261129T053300Z.json SETUP=1 hack/ops/chg-2026-11-28-114-check.sh $E/NN-check-static-$T.txt static --contain`
   - It must print `B1-POD PASS` and `ISOLATION PASS`. Any FAIL: C12 containment runs, then open an incident.
5. **Sessions** (<= 24 h, mode 600, `~/.config/family-ai-eval/schermtest-sessies.json`):
   - `hack/ops/chg-2026-11-28-114-sessions.sh mint $E/NN-check-static-$T.txt`
   - `hack/ops/chg-2026-11-28-114-check.sh $E/NN-check-behaviour-$T.txt behaviour --contain`
6. **After every test run, revoke:**
   ```
   hack/ops/chg-2026-11-28-114-sessions.sh revoke
   ```
   - It sets both Open WebUI users to role `pending`, which kills every token they hold; JWTs are stateless, so the role is
     the revocation.
   - It blanks the tokens in the session file.
   - `status` shows the roles. The next `mint` re-activates them.

## Rollback (everything)

`hack/ops/chg-2026-11-28-112-rollback.sh $E/NN-rollback-$T.txt dry`, then `apply`. It runs after the Git revert is on
origin/main (guards). Team objects only, by literal name.

## Notes

- Rotating `MODEL_API_KEY` touches the family pods and these test pods together (Argus answer 6).
- Test SOULs come from Mack's `bin/test-prompts` only. To rebuild:
  1. Run `hack/ops/chg-2026-11-28-114-b1/assemble_delivery.py`.
  2. Run `hack/family-ai/build-bundle.sh test|test-kind <delivery>`.
  3. Re-run B1 (ev 01) before deploying.
- B11: the family plugins (99fb4183 / 82fafe60 / 372a47ad) are never refreshed by this change. The check reads them back.

## Hermes profile pods: restarts and exec (tsk-2026-12-20-993, -991, -992)

- Never run `hermes` as root in a profile pod: it leaves root-owned files (measured: `installs/<id>/.install.lock`)
  and the gateway, which runs as 10000, then crash-loops on restart. Use
  `setpriv --reuid=10000 --regid=10000 --clear-groups env HOME=/opt/data HERMES_HOME=/opt/data hermes ...`.
  Since 2026-12-20 the component `hermes/components/start-robust` repairs it on every start (initContainer
  `fix-owner`) and acknowledges turns lost in a restart (postStart `discard-unknown`, counts in the app log).
  Rollback: `git revert` of the `components:` lines.
- Same for plugins (tsk-2026-12-22-913): never load a plugin as root in a pod (a probe, `python3 -c`, importlib). Run it
  as uid 10000 and with `python3 -B` (PYTHONDONTWRITEBYTECODE=1): a root `__pycache__` in `plugins/` blocked seed-once
  on 2026-12-22. `fix-owner` now also repairs `plugins/`, `.plugins.old` and `.plugins.new`, and the app env sets
  PYTHONDONTWRITEBYTECODE=1 (read on the pod that it is live; the production stop of 23-12 to 03-01 was withdrawn 22-12).
- Memory (F5): the family provider plugin forces thinking off; with thinking off the Studio model often answers
  "onthoud dat ..." with a confirmation and no memory tool call (measured 5 of 6 prompts). `reasoning_effort` in
  config.yaml does not change that (the plugin ignores it). Open: tsk-2026-12-20-991.
- Waiting (F9): MTPLX on the Studio runs `scheduler_mode serial`, one request at a time by design (prefix reuse,
  studio-family-ai/mtplx/README.md); a short question waits for a long answer (measured 17.5 s behind 800 tokens,
  direct to the Studio). Open: tsk-2026-12-20-992.
