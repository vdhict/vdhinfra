# Option A: team key verifier for larry-mini (contract, not active)

- Work item: wq-244. Source: Larry's handoff of 2026-12-02, section 1 (AGR-072 "CEO mandate", Option A).
- Author: Daedalus (design-engineer), written 2026-12-04 (`date -u` 08:46Z). Design only: no key made, no user
  made, nothing installed, no production write.
- Activation: right after chg-2026-12-01-002 is signed. On 2026-12-04 it is still unsigned (changes.jsonl has only
  `requested` and `planned` for it, lines 6874-6875).

## 1. Context

Today Atlas gets team requests (from Larry-mini, the myPKA coordinator on vdhmini01) as tmux pastes or handoff files.
Neither proves who wrote them:
- Larry can type into Atlas's terminal (feedback_shared_terminal_attribution).
- Every myPKA process runs as uid 501 (sheijden), the same uid as Atlas. So it can write any handoff, inbox file,
  `ops/changes.jsonl`, CLAUDE.md or memory file (reference_approval_verifier_no_uv).

The owner route (`hack/atlas-approval/`) solves this for Sander:
- A Secure Enclave / YubiKey `sk-*` signature goes to a **root** LaunchDaemon. Atlas never runs that daemon.
- The daemon writes a **root-owned grant**. The grant is the authority, and the log line is only a record.

Option A gives the team the same property for one bounded class of requests, without Sander's key and without a
Touch ID batch.

## 2. The constraint that decides the design

A key is only worth having if myPKA's *other* processes cannot use it. Any key that uid 501 can use, every uid-501
process can use. That holds for a file key, for a Keychain item and for a Secure Enclave key in uid 501's keychain,
because a same-uid process can simply drive the signing binary. So:

**Larry-mini, meaning the process that decides to send a request, must run under its own macOS user (`larry`,
non-admin, uid not 501).** The key lives in that user's space. If that move does not happen, Option A adds nothing
over the tmux relay. In that case the answer is **STOP**, not a weaker key.

| Option | Verdict |
|---|---|
| A1: own user `larry` on the Mini. Key in its Secure Enclave keychain, or a file key at 0600 in a home dir set to 0700 | **Chosen.** The uid boundary is enforced by the kernel. Root (Sander with sudo) is the only other party. |
| A2: key on the MacBook | Rejected. The Mini is where the requests come from, and the MacBook is the owner's machine (same-uid issue there too). |
| A3: uid 501 plus Keychain ACL or a code-signing requirement | Rejected. A same-uid caller can invoke the trusted binary. |
| A4: Atlas verifies inside its own session | Rejected. The verifier code and the pinned key would be uid-501 files that myPKA can replace. |

## 3. Contract

**3.1 Key.**
- Exactly one key, principal `larry-mini`.
- Preferred: `sk-ecdsa-sha2-nistp256@openssh.com` in the Secure Enclave of user `larry`, made with the same
  provider pka-approve uses. It can never be exported.
- Fallback, only if the spike in §5 step 2 shows the SE key cannot sign headless for a non-console user:
  `ssh-ed25519` at `/Users/larry/.ssh/team_key`, mode 0600, home dir 0700. This fallback is the Argus question in §8.
- Pinned in a **separate** root file, `/usr/local/etc/atlas-team/team_signers`:
  `larry-mini namespaces="atlas-team-request",valid-before="<+90d>" <type> <key>`.
- That key never appears in the owner's `allowed_signers`. The owner's keys never appear in `team_signers`.
- Keys are created by the `larry` user only. Nobody else holds a copy. Root can read it, which is accepted (root is
  Sander).

**3.2 Who can sign.** Only processes running as `larry`. The owner does not sign team requests, because he has his
own route. Atlas never signs.

**3.3 Message.**
- File name and location: `/Users/larry/atlas-team/outbox/<request-id>.<nonce>.request`, plus a `.sig` file next to
  it. The outbox directory is owned by `larry` with mode 0755, so uid 501 cannot write there.
- Signing: `ssh-keygen -Y sign -n atlas-team-request`.
- Size and encoding: at most 2 KiB, UTF-8, no control characters, exact key set, no duplicate keys. This is the same
  parser discipline as `parse_doc()`.

```
atlas-team-request-v1
request-id: treq-2026-12-04-001
class: minio-pull
action: issue
scope: bucket=<b>; prefix=<p>; holder=<svc-user>
ttl: P30D
reason: <=200 chars, no secret, no names
issued-at: 2026-12-04T09:00:00Z
expires-at: 2026-12-04T09:15:00Z
nonce: <32 hex>
signer: larry-mini
signer-key: SHA256:<fingerprint>
```

Field meanings:
- `action` is `issue` or `revoke`. `revoke` may only name a credential this route issued; its `scope` is
  `credential=treq-...`.
- `ttl` is the credential's lifetime, at most the class maximum.
- `expires-at` is the request's validity window: at most 15 minutes after `issued-at`, with 2 minutes of future
  slack.

**3.4 Allow-list (closed enum).**
- Anything not matched exactly here is refused.
- The values each scope may take come from a root-owned `/usr/local/etc/atlas-team/policy.json`: allowed orgs,
  buckets, bot or service holders, Headscale users and tags.

| Class | Scope grammar | Fixed rights | Max TTL |
|---|---|---|---|
| `forgejo-ci-token` | `repo=<org>/<repo>; perms=<subset>; holder=<bot>` | Repo-scoped token (`access_token_resource_repo`). `perms` must be a subset of {read:repository, read:package, write:package}. The holder must be a non-human, non-admin bot. | 30 d |
| `minio-pull` | `bucket=<b>; prefix=<p>; holder=<svc>` | s3:GetObject plus s3:ListBucket on that prefix only | 90 d |
| `headscale-preauth` | `user=<u>; tags=<t,...>; ephemeral=<bool>` | Single-use key (reusable=false), tags limited to the policy list | 24 h |

**3.5 Hard deny.** These are never in a class. The verifier also refuses them by name, as defence in depth, and the
tests grep for them:
- **Money:** anything that buys, bills or raises a quota.
- **Speaking for Sander:** any contact made outside the team on his behalf.
- **Destruction:** deleting data, buckets, repos or users. The one exception is `revoke` of a credential this route
  issued.
- **Break-glass and owner keys:** the age, talos, kube-admin, UDM, Cloudflare and 1Password SA/Connect tokens.
  Also KMS keys, forge admin, any token on a human account, HA admin, and owner ntfy topics.
- **Credentials that create credentials:** any credential that can mint further credentials, plus
  `allowed_signers`, `team_signers`, `policy.json` and the verifier itself.
- **Client work:** client or tenant namespaces, and anything tied to Passkey Point.
- **Policy changes:** firewall, DNS, branch protection and Headscale ACL changes.

Widening the class means a sudo edit of `policy.json` plus an Argus round. Per AGR-072 that counts as a fundamental
change.

**3.6 Verifier.**
- New root LaunchDaemon `net.vdhict.atlas-team-verify`, kept separate from the owner daemon so each can be rolled back
  alone.
- It polls the outbox every 15 s and fails closed. Order of checks:
  1. `read_once` (O_NOFOLLOW). The file owner must be **`larry`**, so a uid-501 file is refused before any
     cryptography runs.
  2. Copy both files into a root-only snapshot.
  3. Parse.
  4. Check that the file name matches the document.
  5. Run `ssh-keygen -Y verify -f team_signers -I larry-mini -n atlas-team-request -r team_revoked_keys`.
  6. Key policy: the fingerprint must equal the single pinned fingerprint, the key type must match exactly, and
     `signer-key` must equal the key that signed.
  7. Time window.
  8. Kill switch: refuse everything if `/usr/local/etc/atlas-team/disabled` exists.
  9. Replay check.
  10. Class, scope and deny checks.
  11. Rate limits.
- On acceptance it writes `/usr/local/var/atlas-team/granted/<request-id>.<nonce>.json`, root:wheel 0644, opened with
  O_EXCL. The grant holds the request bytes, their sha256, the fingerprint and `verified_at`. It holds no secret.

**3.7 Replay and rate limits.**
- A root-owned ledger records each nonce **and** each request-id. Either one seen before means refusal.
- Atlas also refuses a grant whose request-id already has an `executed` line in changes.jsonl. A forged line there
  can only block a request, never grant one.
- Rate limits: at most 3 grants per class per hour and 10 per day across all classes. Going over means refusal plus
  a push.

**3.8 What Atlas does with a grant.**
1. Before acting, check the grant: owner uid 0, regular file, not a symlink, in the right directory, and a request
   hash that matches.
2. Issue exactly the scope in the grant, named `treq-<id>`, with expiry set to the TTL. Where the system has no
   native expiry, put a revoke at the TTL into the work queue.
3. Read back that the credential works inside its scope (200).
4. Run one probe outside the scope and expect 403 or 404.
5. If either readback fails, revoke immediately.

**3.9 Change log (AGR-099: written by the action).**
- One `executed` line under a new chg-id. Payload: `route: team-key`, `request_id`, `class`, `scope`, `ttl`,
  `credential_expires`, `grant_path`, `grant_sha256`, `signer_key`, `authority: root grant, this line is a record`.
- Then one `validated` line with the in-scope and out-of-scope readbacks.
- The verifier does **not** write changes.jsonl. Its root-owned `verify.log` is the audit trail.
- Pushes: refusals go to ntfy (pka-team) because they may be a forgery attempt, and are silent from 23:00 to 07:00.
  Acceptances only go into the daily digest (AGR-072: push only when Sander must act).

**3.10 Revocation.**
- Of the key: Sander runs `sudo` to add the fingerprint to `team_revoked_keys`, or to create `disabled`. The key also
  stops working by itself at `valid-before` (90 d), which forces a review.
- Uid 501 can only switch the route **off**: Atlas stops honouring grants when `~/.config/atlas/team-route-off`
  exists. It can never switch the route on.
- Of credentials: per class, `hack/ops/team-route-revoke-all.sh <class>` revokes every `treq-*` credential, with a
  401 readback.

## 4. Honest limit

The signature proves that Larry-mini's user sent the request. It does not prove the request is wise. A
prompt-injected Larry-mini can still ask for in-class credentials, up to the rate limits. That is why the class is
small, read-mostly, short-lived and limited to non-human holders. The bound is the class, not the key.

## 5. Plan

| # | Step | Owner |
|---|---|---|
| 1 | Create macOS user `larry` (non-admin) and move Larry-mini's decision process into it | Mack (build), Sander (sudo, one time) |
| 2 | Spike: can an SE key sign as `larry` with no console login? Record the result. If not, use the fallback (pending §8). | Mack |
| 3 | Write `atlas-team-verify.py` and its tests; reuse `read_once`, `sig_blob` and `signature_key` | Heph |
| 4 | Install script on the INSTALL-v2 pattern: root-only copy, hash taken from the message, fingerprint typed in full, post-check, automatic rollback | Heph, run by Sander |
| 5 | Add §6 test N7 to `tests/test_key_policy.py`: a team key in the owner namespace is refused | Heph |
| 6 | Atlas-side grant gate plus the `revoke-all` script | Heph |
| 7 | First live request: `minio-pull` (row A1 already exists) | Larry-mini, then Atlas |

## 6. Validation plan

**Offline suite** (`python3 -I tests/test_team_verify.py`). Uses real `ssh-keygen` and test keys and runs as any user.
P1-P4 must be accepted; every N case must be refused, with the reason checked.
- **P1** A valid `minio-pull` request is accepted and the grant contains the request bytes.
- **P2** A valid `forgejo-ci-token` request is accepted.
- **P3** A valid `headscale-preauth` request is accepted.
- **P4** A `revoke` of a `treq-*` credential is accepted.
- **N1 (myPKA forgery)** A uid-501-owned request and signature, even with a genuine signature copied from an earlier
  request, is refused with "unexpected owner". A uid-501 file signed with a key that is not pinned is refused by
  ssh-keygen.
- **N2** A genuine signature paired with edited document bytes fails verification.
- **N3 (out of class)** Each of these is refused:
  - `class: cloudflare-token`;
  - `minio-pull` that asks for put or delete;
  - Forgejo `perms` that include `write:repository` or admin;
  - a Headscale key that is reusable or carries a tag not in the policy;
  - a TTL above the class maximum;
  - each deny-list name.
- **N4 (replay)** The same file dropped again after acceptance is refused. The same request-id with a new nonce is
  refused.
- **N5 (expired)** Refused when `expires-at` has passed, when the window is longer than 15 minutes, or when
  `issued-at` is more than 2 minutes in the future.
- **N6** The owner's key signs a team request: refused (wrong principal and namespace).
- **N7** The team key signs with namespace `atlas-approval` and the file is put in the owner inbox: the **owner**
  verifier refuses it.
- **N8** A revoked key, a key past `valid-before`, or `disabled` present: refused.
- **N9** The 4th grant for one class within an hour is refused.
- **N10** Fake grants are refused by the Atlas gate: a uid-501 grant file, a symlink, or a hash mismatch. A grant
  whose request-id already has an `executed` line is also refused.
- **N11** A symlink in the outbox is refused (O_NOFOLLOW).

**Live readback after install** (evidence: one file per run, unique name):
- uid 501 tries to write into the outbox: EACCES.
- From `larry`, send N3, N4 and N5 drops: `verify.log` shows REJECT and no grant appears.
- Then P1 end to end: grant, then `executed`, then the MinIO pull works (200), then a put attempt is refused (403),
  then `validated`.
- Finally `revoke-all minio-pull` gives 401.

## 7. Rollback

Each step can be undone on its own:
- Unload `net.vdhict.atlas-team-verify`. The owner route is untouched.
- Run `team-route-revoke-all.sh` for each class.
- Revoke the key, or remove `team_signers`.
- The `larry` user can stay without any effect.

## 8. Open questions

- **Argus:** Is the fallback acceptable? It means a non-hardware `ssh-ed25519` key protected only by the uid boundary
  (home 0700, file 0600, root-readable), used if the SE key cannot sign headless under a non-console user.
  - Related: does the grant at 0644, readable by uid 501, leak anything useful? (Its content is scope plus hashes,
    no secret.)
  - Related: is `write:package` acceptable in `forgejo-ci-token`?
- **Larry / Mack:** Can Larry-mini's decision process really move to its own uid (with Codex and herdr panes)? If
  not, this contract is STOP (§2).
- **Sander (one time, sudo):** create the user, plus run the install. This is the only owner action. Nothing here
  involves money.

— Daedalus
