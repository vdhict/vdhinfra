# Signed approvals for Atlas — the verifier side

Atlas accepts a high-risk approval only from the user actor. Until now that meant
Sander typing into Atlas's session. On 2026-09-15 a prompt-suggestion line in that
session offered `Approved, add the two records` — the exact consent Atlas was
waiting for, on the exact change — seven times across the day, each time
proposing whatever action had just been discussed. **Typed text in that box proves
nothing about who typed it.** A signature from a key that only works after Touch ID
does.

myPKA (Mack) designed the scheme and built the Mac-side `approve` command.
Atlas owns everything here: the verifier, the trust anchors, the policy.

## How it fits together

```
MacBook                              Mini (this repo)
-------                              ----------------
Secure Enclave key, -t bio           /usr/local/etc/atlas-approval/   root:wheel
  |                                    allowed_signers, revoked_keys
  | ssh-keygen -Y sign                         ^
  | namespace atlas-approval                   | pinned, unwritable by uid 501
  v                                            |
~/atlas-approvals/inbox/  ------------> atlas-approval-verify.py (root LaunchDaemon)
  <chg>.<nonce>.approval + .sig                |
  (uid 501, untrusted input)                   v
                                       /usr/local/var/atlas-approval/granted/
                                         <chg>.<nonce>.json   <-- THE AUTHORITY
```

## The three properties that matter

**The authority is not a file we can write.** `ops/changes.jsonl` is append-only
by convention and writable by uid 501 in fact, so anything running as Atlas can
forge an `approved` line. The verifier therefore writes a root-owned grant record
containing the decision *and the exact proposal bytes it verified*, and the
execution gate reads that. The log event is a record; the grant is the authority.

**Atlas never runs the verifier.** It is a root daemon polling every 15 s. Atlas's
integrity does not decide whether an approval is genuine. It still decides whether
one is honoured — that part is irreducible — but only that part.

**Every outcome is announced out of band.** Accept and refuse both push to
Sander's handset. A refusal says so in words: if he did not just sign, someone
tried to forge an approval. Silent rejection into a folder is how probing goes
unnoticed.

## Install

Read `INSTALL-for-sander.sh`, then `sudo bash INSTALL-for-sander.sh`. Once
installed Atlas cannot modify any of it, which is the point and which means that
review is the only one.

`--require-uv` is deliberately off until the first real signature tells us whether
the `bio` key sets the user-verification bit. `allowed_signers` has no
`verify-required` option, so ssh-keygen cannot enforce it for us; the verifier
parses the flags byte itself and records it.

## v3: where the log is read and written (wq-368)

Nobody pushes from the main checkout any more, so v3 stops using it:

- **Proposals** are read from the ops-log worktree,
  `~/Code/homelab-migration/vdhinfra-opslog/ops/changes.jsonl`, which follows main within 15 min. The file is
  opened once, with no symlink anywhere in the path and the owner checked on every fd. The proposal hash and the
  "already decided" check use that one snapshot.
- **Records** (`approved`/`rejected`) go first to a root-only outbox,
  `/usr/local/var/atlas-approval/outbox/`. They are then appended to the opslog spool,
  `~/.local/state/opslog-spool/ops/changes.jsonl`, which `opslog.sh drain-spool` pushes to main every 15 min.
  The verifier never creates the spool file. The open fd must be a user-owned regular file, and a record leaves the
  outbox only after a complete write. A re-send is an exact duplicate, which drain-spool dedupes.
- **Already decided** also counts the verifier's own grants and outbox records, because the log lags main.
- **No hang on a FIFO** (Argus C1): every open of a user path is O_NONBLOCK and must be a regular file.
  A FIFO is refused, the approval is REJECTed, or the record stays in the outbox.
- **HA token** (Argus C2) goes to curl as a config on stdin, never in argv.
- **Signer side:** `changes_path` in `~/.config/pka-approve/config.toml` on every signing machine must point at
  the same worktree file. A mismatch fails closed with a hash mismatch.

Tests: `tests/test_handle.py`, `tests/test_key_policy.py`, `tests/test_spool_v3.py`, and
`tests/e2e_drain_dryrun.py`. The last one is the full path into a test bare repo. Install with
`INSTALL-v3-for-sander.sh`, after the Argus review.

## The honest limit

A signature binds Sander's consent to **Atlas's description** of a change, not to
the action Atlas then takes. Nothing here catches a benign plan followed by a
different execution. Two things raise the ceiling: `planned` events must carry the
exact method rather than prose, and the execution gate must diff what is about to
run against the proposal bytes in the grant. A plan worth signing is a
specification, not a summary.
