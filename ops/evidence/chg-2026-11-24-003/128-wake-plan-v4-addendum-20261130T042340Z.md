# chg-2026-11-24-003 / wq-203: v13c wake plan v4 addendum (tools + S0 tool check + B3 stderr), for the night of Mon 30-11

k8s-engineer (Heph), written 20261130T042340Z (date -u) on vdhmini01. Task tsk-2026-11-17-110. Write-once.
Reads on top of 120-wake-plan-v2 and 122-wake-plan-v3-addendum; 125- (v4 rebase + C4c) stays valid as history.
It answers inc-2026-11-29-001 / 127-b3-verify-fail-stop-20261129T223554Z.txt: cosign and crane were not installed on
vdhmini01, and the verify script sent cosign stderr to /dev/null, so a missing binary read as a signature FAIL.
Nothing in this addendum touches the cluster. Argus delta review is needed before tonight (new S0 step + changed B3 script).

## 1. Tools pinned and installed (fix proposal (1) of 127-)

- `.mise.toml`: `"aqua:sigstore/cosign" = "3.1.4"` (released 2026-10-20) and `"aqua:google/go-containerregistry" = "0.22.1"`
  (crane, released 2026-09-04). Both are the newest releases at least 14 days old on 2026-11-30 (cosign 3.1.5/3.1.6 are
  from 24/25-11, too new). Same `aqua:` style as every other pin in the file, so the Renovate mise manager picks them up.
- `.renovaterc.json5`: new rule after the mise auto-merge rule: these two packages need `minimumReleaseAge: "14 days"`.
- Installed with `mise install` from a fresh worktree on origin/main 17090795, with `-v`:
  - cosign: mise aqua backend downloaded `cosign_checksums.txt` + `.sigstore.json`, "cosign (bundle) verified",
    "Cosign verified", then checksum of `cosign-darwin-arm64`.
  - crane: checksum of `go-containerregistry_Darwin_arm64.tar.gz` (GitHub API digest).
  - mise settings: aqua.cosign, aqua.slsa, aqua.github_attestations, aqua.minisign all true. No lockfile in this repo.
- Measured:
  - `cosign version`: GitVersion v3.1.4, GitCommit 0e48502cf5ef34e2e60bbd3617aa19945712f705, BuildDate 2026-10-20T17:33:02Z.
    Binary `~/.local/share/mise/installs/aqua-sigstore-cosign/3.1.4/cosign`, sha256 `9f9b8cd557cf2e5b3df3373a00baa005a86b02391e3e06dd0ce37b3a1533d3a4`.
  - `crane version`: 0.22.1.
    Binary `~/.local/share/mise/installs/aqua-google-go-containerregistry/0.22.1/crane`, sha256 `712be73700414edb792c9d7dd07315ff6ef1200decd6b2363e4ab834babb302d`.
- Resolution in the wake: the S0 check and the B3 verify script call these ABSOLUTE pinned paths (the plan's style, as
  `OOB=$HOME/...`). They do not depend on PATH, on the main checkout's `.mise.toml` (which has unrelated local edits and
  no cosign/crane) or on a Renovate bump landing on main before tonight. Do not run `mise prune` / `mise uninstall`
  before the wake.

## 2. New S0 step S0.7: tool check (fix proposal (2) of 127-), its own call, read-only, tokenless

```
TS=$(date -u +%Y%m%dT%H%M%SZ); D4=~/Code/homelab-migration/backups/chg-2026-11-24-003/scripts-v4
bash $D4/chg-2026-11-24-003-s0-tools-check.sh > ops/evidence/chg-2026-11-24-003/<next free nr>-s0-tools-check-$TS.txt 2>&1; echo "rc=$?"
```

- T1: both binaries at the pinned paths, sha256 = the values in section 1, `cosign version` = v3.1.4, `crane version` = 0.22.1.
- T2 positive: keyless `cosign verify` of `registry.k8s.io/pause@sha256:ee6521f290b2168b6e0935a181d4cff9be1ac3f505666ef0e3c98fae8199917a`
  (pause:3.10) with identity `krel-trust@k8s-releng-prod.iam.gserviceaccount.com` and issuer `https://accounts.google.com`.
  It needs rc 0 AND cosign's "code-signing certificate was verified" line.
- T3 negative: the same image with identity `not-the-signer@example.invalid`. It needs rc != 0 AND cosign's
  "none of the expected identities matched". Any other error (network, TUF, registry) is not a good negative and fails the check.
- T4: anonymous `crane digest` of the desk list on the forge. It needs rc 0 or the registry's UNAUTHORIZED/DENIED answer.
  A connect/DNS/TLS error fails the check (this catches macOS local-network privacy for the new binaries).
- It runs with an empty DOCKER_CONFIG and unsets COSIGN_PASSWORD/COSIGN_PRIVATE_KEY/COSIGN_KEY/REGISTRY_AUTH_FILE/GITHUB_TOKEN/
  GH_TOKEN/SIGSTORE_ID_TOKEN. So no credential exists for it, and no token is minted.
- PASS = rc 0 and last line `S0 TOOLS: PASS ...`. Anything else = S0 red -> stop, no wake, report (as for every S0 item).
- Measured today: `128-s0-tools-check-20261130T042303Z.txt`, rc 0. T2 PASS (signature verified), T3 PASS (cosign rc 12, identity
  mismatch), T4 PASS (forge UNAUTHORIZED = reachable). Fail-closed shown offline: with the pinned binaries absent the check
  exits 1 with `S0 TOOLS: FAIL (T1 cosign not found ...)` (case 16 in 128-b3-verify-offline-test-*).

S0.6 also checks: `(cd ~/Code/homelab-migration/backups/chg-2026-11-24-003/scripts-v4 && shasum -a 256 -c SHA256SUMS)`, all OK.

## 3. B3 change: verify script v2 (fix proposal (3) of 127-)

Staged copy `backups/chg-2026-11-24-003/scripts-v4/` (dir 0700, scripts 0500, `SHA256SUMS` 0444). It is the same file as
`hack/ops/` on branch `fix/chg-2026-11-24-003-wq-203-tools`:
- `chg-2026-11-24-003-b3-verify.sh` sha256 `c95d1345b6ec25c88e606e4370b3d81e6b9bbb1c7851d89581e7bf315cc92057` (was e9fc485e).
- `chg-2026-11-24-003-b3-verify.test.sh` sha256 `3908e43b6bde11ab7d1d5d1be50996a584a6f26b96d5745a60d3a6475eadda9d`.
- `chg-2026-11-24-003-s0-tools-check.sh` sha256 `2cffd69722fe95467afabbd139156359aaa564888e4c833c07eb6f484d113c14`.
The branch first imports e9fc485e unchanged, then changes it, so `git diff` of the second commit is the reviewable delta.

What changed:
- Stderr: every cosign/crane call keeps its stderr in the verify log, under `   stderr| `, followed by `   rc=<n>`. Before, it went to /dev/null.
- Redaction: the stderr is redacted before it is written:
  - Bearer/Basic values;
  - `"auth"`/token/password JSON fields;
  - `token=`/`access_token=`/`password=`/`secret=` values;
  - JWTs;
  - bare 40-hex strings (the Forgejo token shape).
- stdout of `cosign verify` (the payload JSON) stays out of the log, as before.
- Tools are resolved at the pinned absolute paths, and the log records path, sha256 and version. Missing or wrong-version
  tools now give `FAIL: tool ...`, distinct from a signature FAIL. COSIGN_BIN/CRANE_BIN override the paths for the offline
  test only; the B3 command below does not set them, and the log would show any override.
- crane errors go through `fail` with a message. Before, a crane error was a bare set -e exit.
- The script refuses any argument, so no token can arrive through its argv.

Unchanged:
- Exit semantics: 0 only after `B3 VERIFY: PASS`; any FAIL = exit 1.
- The token route: the wrapper `scripts/chg-2026-11-24-003-palamedes-read-token-b3.py` 7ee0f6a5 is unchanged. It mints
  read:package, writes it only to `$DOCKER_CONFIG/config.json` (0600), revokes in `finally`, and scans the log for the
  token and the auth string (rc 99). The token is never in argv, env values or the log.
- All digests, commits, labels and the OOB key prefix.

Evidence:
- Offline test `128-b3-verify-offline-test-20261130T042303Z.txt`: 16 ok, 0 wrong.
  - It uses stubs and random fake secrets. PASS gives exit 0; a bad signature gives exit 1 with cosign's error kept and
    every fake secret redacted; a crane error gives exit 1; missing or wrong-version tools give `FAIL: tool`.
  - No DOCKER_CONFIG means a refusal, an argument means a refusal, and S0 fails closed.
- Real tokenless dry run `128-b3-verify-tokenless-dry-20261130T042303Z.log`: run with the real binaries and an empty
  DOCKER_CONFIG.
  - Tools v3.1.4/0.22.1 are found and the OOB key prefix 6ad2a90a is OK.
  - The first verify exits 1, and the log now shows the cause: `UNAUTHORIZED` from the forge token endpoint. On 29-11 the
    same stop showed nothing.

B3 command for tonight (replaces the `D=` verify path of 120- section 3; the wrapper path stays in `scripts/`):
```
cd ~/Code/homelab-migration/vdhinfra; TS=$(date -u +%Y%m%dT%H%M%SZ); export PP_SCRATCH=<session scratchpad>
D=~/Code/homelab-migration/backups/chg-2026-11-24-003/scripts; D4=$D/../scripts-v4
(cd $D && shasum -a 256 -c SHA256SUMS) && (cd $D4 && shasum -a 256 -c SHA256SUMS)
python3 -I $D/chg-2026-11-24-003-palamedes-read-token-b3.py $D4/chg-2026-11-24-003-b3-verify.sh ops/evidence/chg-2026-11-24-003/<nr>-b3-verify-$TS.log > ops/evidence/chg-2026-11-24-003/<nr>-b3-token-lifecycle-$TS.txt 2>&1; echo "rc=$?"
```
- PASS: rc 0 and `B3 VERIFY: PASS`. The lifecycle checks are as in 120- section 3, and the lifecycle shows `verify ... sha256 c95d1345...`.
- Stop rules: unchanged.
- T4 (read:package is enough for cosign/crane reads) is still unmeasured until the run. If it is not enough, the log now
  names the registry error instead of hiding it.

## 4. Bundle v4 and the rebase rule (fix proposal (4) of 127-)

- v4 bundle: `~/Code/homelab-migration/backups/chg-2026-11-24-003/wake-commits-v4-W1-W2-W2b-c3b9b59-on-866dd6c1.bundle`.
  - sha256 `da03097b8b7c98ef88fa9b270bc9b50ed04e8af70079465a2a12659e730e7223`, in `SHA256SUMS-v4` (0444).
  - Re-checked today: `shasum -a 256 -c SHA256SUMS-v4` OK.
  - Its head is `refs/heads/chore/pp-wake-v13c-v4` 2eb9c6ca: W1 3593bad7, W2 b0a7b854, W2b 2eb9c6ca (125-).
- Rule: the v4 SHAs are pushable only while origin/main = 866dd6c1872393c59cd79567128b95d391f2a355. If main has moved,
  rebase again in a fresh worktree on the new origin/main and redo C4c exactly as in 125-, before S2:
  - S0.1 path list on `866dd6c1..origin/main`: 0 commits;
  - C4b grep: 0;
  - cherry-pick: 0 conflicts;
  - per commit, IDENTICAL `git show --format=`, patch-id, and author/date/message;
  - `git diff <base> <W2b>` cmp IDENTICAL;
  - render digest c14176a4fae28a11;
  - gitleaks clean and client-term check 0.
  Then:
  - write a new bundle v5 write-once with `SHA256SUMS-v5` (v1 to v4 and their sums untouched);
  - substitute the new W1/W2/W2b SHAs in S2/S3/S7/section 9 and record them in the rebase evidence file.
  - Any C4c item not met = stop, no wake, report; that case needs a new Argus look. Never force.
- Main has ALREADY moved: origin/main = 17090795 at this writing. 866dd6c1..17090795 = one commit (Argus posture scan
  chg-2026-11-30-001, only ops/changes.jsonl + ops/incidents.jsonl).
- Main WILL move again when Atlas pushes this wq-203 branch after Argus. Its diff touches `.mise.toml`, `.renovaterc.json5`,
  `hack/ops/chg-2026-11-24-003-{b3-verify,b3-verify.test,s0-tools-check}.sh` and `ops/evidence/chg-2026-11-24-003/128-*`.
  None of these is in the S0.1 path list or the C4b pattern.
- So tonight's wake needs the rebase plus C4c again. That is expected, not a stop.

## 5. Order tonight (deltas only)

S0.1 (against 866dd6c1, rebase+C4c per section 4 if main moved) -> S0.2..S0.6 as before (+ scripts-v4 sums) -> **S0.7 tool
check** -> B3 with the scripts-v4 verify -> S2... unchanged with the new SHAs.

## 6. Rollback of this addendum's changes

`git revert` of the wq-203 commits. The installed binaries are inert files under ~/.local/share/mise/installs and can stay.
The staged scripts-v4 dir is read-only and unused once the plan no longer names it.
