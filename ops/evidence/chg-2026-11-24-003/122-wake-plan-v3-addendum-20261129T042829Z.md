# chg-2026-11-24-003 / wq-121: v13c wake plan v3 addendum (rebase + S0.5 rule fix), for the night of Sun 29-11

Written 20261129T042829Z (date -u) on vdhmini01 by k8s-engineer (Heph). Team decision Larry 052424.
It is an addendum to 120-wake-plan-v2-20261127T072809Z.md. Everything in 120- stands except the items below.
It answers the S0 NO-GO in 121-s0-preflight-20261128T221440Z.txt (S0.1 and S0.5).
Nothing was pushed, minted or applied, and the cluster was not written.
The only cluster calls were `get` plus `--dry-run=server` (key-out.sh dry and the restore manifest).
AGR-109: tests are the gate. Argus does a delta review of this addendum before the 20:00 go/no-go.

## 1. New base and new wake SHAs (replaces 120- section 0 "Baseline" and the section 1 table SHAs)

| | v2 (120-, on 35bf1489) | v3 (this addendum) |
|---|---|---|
| Base origin/main | `35bf1489d11e6139ea33a9c2b700fc6da93401e2` | **`6236d8f0cfca23962ee42d9015169536ae4d123e`** (24 commits after 35bf1489; fetched 20261129T042819Z) |
| W1 | `e3299846a12be66a2dd7cde89e75c49e544fe4b9` | **`a0db27a4f3bcc4bd052cb1ec610c7b3537b1e0f7`** |
| W2 | `c409af345456cb5ab27323980360f40e5d18c07c` | **`3ae78f4d1fab551c62e10d75f48bfe9c2934c312`** |
| W2b | `ed9f28016da5fb9185caa79e90c6657cc4873558` | **`c31415dd81cde1ebc2026bf464ef098d6e2325eb`** (= HEAD) |
| Branch in bundle | `refs/heads/chore/pp-wake-v13c-v2` | **`refs/heads/chore/pp-wake-v13c-v3`** |

How it was made: a scratch worktree on 6236d8f0, `git fetch` of the v2 bundle (shasum OK against SHA256SUMS), and
`git rebase 6236d8f0` (no hooks, author data kept). The result was **0 conflicts**.
None of the 12 files in the wake diff was touched on main between 35bf1489 and 6236d8f0 (`git log 35bf1489..6236d8f0 -- <12 files>` is empty).

Old vs new, per commit (`git show --format=` of each commit, then `diff`):

| Id | patch-id --stable (old = new) | changed lines old vs new | stat | message, author |
|---|---|---|---|---|
| W1 | f31f9f08f339bd1ff92fadb6e7a1fa64711c28a5 EQUAL | 0 | 8 files, +6/-14 | same |
| W2 | 44141d44dd53b319f2df163e4a43ca18accb17c9 EQUAL | 0 | 4 files, +15/-6 | same |
| W2b | 6fc724bf6608d86500ef05f73dafb40de474ec9c EQUAL | 0 | 6 files, +18 | same |

The patches are byte-identical, including the hunk headers and index lines, so not even the context lines moved.
`git diff 35bf1489 ed9f2801` and `git diff 6236d8f0 c31415dd` are identical.

The re-render (section 1 checks) was done with kustomize 5.7.1 on 9 dirs, all rc=0: both .NET desk/migrate/db, devtenant/e2e-dotnet/app, devtenant/base/app, lab-passkey/passkey-point/app.
- The 9 rendered outputs of v3 (c31415dd) are **byte-identical** (`diff -r`) to the same render of v2 (ed9f2801).
- `passkey-point-dotnet@sha256:4ae7bb9a` 6x; abfa7f25 0.
- `c72abf6` 0 in the render and in kubernetes/ + docs/.
- `passkey-point-migrate-c3b9b59` 2x; `runAsUser: 65532` 6x; `cnpg.io/hibernation` 0.
- Deployments: desk + TS api/web replicas 1; portal/roster stay 0.
- 3 CronJobs `suspend: true`: passkey-point-e2e, passkey-point-e2e-dotnet, devtenant-refresh-contractor-new.
- e2e-dotnet env: E2E_COMMIT c3b9b596..., E2E_LAB_IMAGE_DIGEST 4ae7bb9a.
- e2e image efdda5bc: 3x, against "2x" in 120-. The third hit is the nightly passkey-point-e2e CronJob in devtenant/base/app, which already pins efdda5bc on 35bf1489 (2 hits in that file alone). The v2 render gives the same 3, so this is a counting note on 120-, not a change.
- gitleaks `6236d8f0..HEAD --redact`: no leaks. `+` lines (39): client-term check 0 hits (373 terms loaded), no names, no secrets.
- Round trip: a fresh worktree on 6236d8f0 plus a fetch of the v3 bundle gives `rev-parse HEAD~2 HEAD~1 HEAD` = the three v3 SHAs, and `diff --stat origin/main HEAD~2` = 8 files.

## 2. New bundle (write-once; v1 and v2 bundles and SHA256SUMS untouched)

`~/Code/homelab-migration/backups/chg-2026-11-24-003/wake-commits-v3-W1-W2-W2b-c3b9b59-on-6236d8f0.bundle`
sha256 **`73456d389daeee29695f873b47a60746ade0adaaa4d7ae4276a79ac5d07cef72`**, 7333 B, mode 0600.
Its sum is in the new file `SHA256SUMS-v3` (0444) in the same directory. `git bundle verify` passes. It requires 6236d8f0 and has the head `refs/heads/chore/pp-wake-v13c-v3` c31415dd.

## 3. S0.5 rule change (replaces 120- section 2 item 5, the key-out part)

Defect: "`key-out.sh dry` exits 0" cannot hold while asleep.
- With the key out, its `delete externalsecret --dry-run=server` is NotFound, so rc=1.
- Under `set -e` it also stops before its restore-manifest server dry-run.

Fix: key-out.sh is NOT changed (sha256 23e507ed stays a pinned input). A new checker reads the dry-run output:
- `hack/ops/chg-2026-11-24-003-s05-keyout-check.sh` sha256 `de0020b54dae90f1fea30d336ac92625b0e1066cc39cc9fb0668136d9ab65ba8`
- `hack/ops/chg-2026-11-24-003-s05-keyout-check.test.sh` sha256 `d7d50e022d7e18a61a13f5ff96ea1e3627f6ec48a74b6f3951238e73edda146a`
- A staged copy of both is in `backups/chg-2026-11-24-003/scripts-v3/` with its own `SHA256SUMS` (0444).
- The files are in the vdhinfra working tree, not committed, and not on main. Running them from the staged copy is the route that needs no push.

The new S0.5 key-out item, as its own call:
`bash <scripts-v3>/chg-2026-11-24-003-s05-keyout-check.sh run <wt-on-origin/main>/hack/ops/chg-2026-11-18-001-ar011-key-out.sh`
- Before running it, the checker pins key-out.sh to sha256 23e507ed (FAIL otherwise).
- It then runs `key-out.sh dry` and classifies the result:
  - **PASS (key out)**: dry rc=1 AND the output is exactly the 6-line asleep shape:
    1. a UTC timestamp;
    2. ES NotFound;
    3. Secret NotFound;
    4. `users:  0`;
    5. `cronjob devtenant-refresh-contractor-new suspend=true`;
    6. the dry-run delete NotFound.
  - The checker then runs the same restore manifest (extracted from the pinned key-out.sh) through `kubectl apply --dry-run=server`. This restores the coverage that key-out.sh skips when the key is out.
  - **PASS (key in)**: dry rc=0 plus "restore manifest: server dry-run ok". This is the original rule. S0.2 still requires key out, so the preflight stays red on S0.2.
  - **FAIL**: anything else, rc 1. That includes Forbidden, connection refused, timeout, partial state (ES gone but Secret left, users > 0), CronJob not suspended, extra or missing lines, rc not 0/1, and a hash mismatch.
- The rest of item 5 is unchanged: df >= 15% free, `podman ps` empty.

Tests (scratch, 20261129T0427Z-0428Z):
- Offline (`...test.sh <real capture>`): **14 ok, 0 wrong**.
  - PASS cases:
    - the REAL `key-out.sh dry` capture taken now with the key out (rc=1, 6 lines);
    - the synthetic asleep shape;
    - key in with the dry-run ok.
  - FAIL cases:
    - Forbidden on the dry-run delete;
    - API unreachable (early set -e, 3 lines);
    - timeout on the delete;
    - ES gone but Secret left;
    - users=1;
    - suspend=false;
    - an extra line;
    - rc 2;
    - the asleep shape with rc 0;
    - a bad timestamp;
    - rc 0 with an error line.
- Live `run`, read-only, against the cluster: `S0.5 key-out: PASS (key out)` rc=0, with "restore manifest: server dry-run ok (run by the S0.5 check)".
- Live `run` with an empty kubeconfig (a real other error, no request reaches the cluster): `S0.5 key-out: FAIL (dry rc 1 with 41 lines, the asleep shape has 6)` rc=1.
- Not done: shellcheck (not installed on vdhmini01). `bash -n` is clean for both files.

## 4. S0.1 against the new base (replaces the 35bf1489 base in 120- section 2 item 1)

Tonight's rule: `git fetch origin && git log --oneline 6236d8f0cfca23962ee42d9015169536ae4d123e..origin/main -- <full path list of 120- S0.1>` must be EMPTY.
The full path list is: lab-passkey, lab-passkey-dotnet, lab-passkey-dotnet-maxsession, devtenant, kube-prometheus-stack/app/alertmanager-secret.yaml, docs/runbooks/passkey-point-wake.md, ar011-k4.mjs, ar011-key-out.sh.
If it is not empty, rebase again in this way and record new SHAs. A conflict in those paths means stop.

Measured 20261129T042819Z: origin/main = 6236d8f0, and the result is **EMPTY (0 commits)**.
- f76a4e29, the S0.1 hit of 121-, is now inside the base.
- Its alertmanager-secret.yaml change is +23/-0 (forge-monitoring route only).
- The `KubeQuotaFullyUsed lab-passkey.*` null route that 120- section 10.2 relies on is still present.
- Hashes on origin/main are unchanged: key-out.sh 23e507ed, k4.mjs 8061d644, wake runbook 15613655.

## 5. Knock-on edits to 120- (read these SHAs instead of the old ones)

- S0.6: also `shasum -a 256 -c SHA256SUMS-v3` in the bundle dir, and `shasum -a 256 -c scripts-v3/SHA256SUMS`.
- S2.1: fetch `wake-commits-v3-W1-W2-W2b-c3b9b59-on-6236d8f0.bundle chore/pp-wake-v13c-v3`. Expect `HEAD~2 HEAD~1 HEAD` = a0db27a4 / 3ae78f4d / c31415dd.
- S2.3: push `a0db27a4f3bcc4bd052cb1ec610c7b3537b1e0f7:main`.
- S2.6 rollback: `git revert a0db27a4`.
- S3.1: push `c31415dd81cde1ebc2026bf464ef098d6e2325eb:main`.
- S3.4 rollback: `git revert c31415dd 3ae78f4d`.
- S7.2: `git revert a0db27a4` (or the pushed W1 sha).
- The section 9 rollback table uses the same substitutions.
- If main moves again before the push, the push is still a fast-forward only when the base is unchanged. On a non-ff, follow S0.1: fetch, rebase in a fresh worktree, record the new SHAs. Never force.
