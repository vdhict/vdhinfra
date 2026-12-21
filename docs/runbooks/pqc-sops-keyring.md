# PQC SOPS keyring: state, B3 recipe, B8 retire, rollback

Written 2026-12-21 (tsk-2026-12-03-977). Design and ranking: `docs/design/pqc-sops-age1pq-20261203.md`.
No secret value in this file. Every command prints counts, names or hash prefixes only.

## 1. State measured 2026-12-21 02:30 (vdhmini01)

| Fact | Result | How |
|---|---|---|
| Live `flux-system/sops-age` | key `age.agekey`, 335 bytes, **2 identities**: 1 line `AGE-SECRET-KEY-1`, 1 line `AGE-SECRET-KEY-PQ-1` | kubectl get secret, `base64 -d \| grep -c`, counts only |
| kustomize-controller | v1.9.6, arg `--sops-age-secret=sops-age`; vendors sops 3.13.2 and age 1.3.1 (design section A) | kubectl get deploy, design note |
| Flux | 165 Kustomizations Ready, 0 HelmReleases not Ready, 0 `DecryptionFailed` events | kubectl get ks/hr/events |
| Repo (`origin/main`) | 29 `*.sops.y*ml` files: 28 `recipient: age1pq1...` lines, **0 classic recipients** | grep -c over `git ls-files` |
| Sops CLI / age | sops 3.13.3, age 1.4.0 | `--version` |
| Change log | `chg-2026-12-03-004` executed 2026-12-20T11:20Z, step "PQC track A B7", commit f762c633: PQ-only on 27 files and airmax, PQ-only decrypt 27/27, X25519-only 0/27 | `ops/changes.jsonl` |

Conclusion: **B3 to B7 are done** (B3 as a keyring with both identities, B7 as PQ-only ciphertext). The old card text
"B3 to B7 still to do" was stale. Nothing here changes the cluster keyring. Open: B8 (section 3), Sander's
1Password item and offline copy of the PQ identity (named stop 4), Talos CA window (design section C rank 2).

How the Secret is made: `kubernetes/main/bootstrap/sops-age.sops.yaml` -> `just main bootstrap secrets`
= `sops -d ... | kubectl apply --server-side -f -` (`kubernetes/main/bootstrap/mod.just:57`). It is not Flux-managed.
147 plus Kustomizations reference it under `spec.decryption.secretRef` (`kubernetes/main/cluster/cluster-apps.yaml`).

## 2. Offline proof (no cluster, throwaway keys)

`hack/ops/pqc-sops-offline-proof.sh` creates an X25519 and a PQ identity in a temp dir, encrypts a dummy file to both,
and checks: each identity and the two-line keyring decrypt the dual file; after `sops rotate -i --rm-age <x25519>`
the PQ identity and the two-line keyring decrypt, the X25519 identity fails, the file carries 1 recipient and 0
classic; a PQ-only keyring decrypts. Measured 2026-12-21: 9 PASS, `failures=0`. Rerun before any keyring change.

## 3. B8 retire the X25519 identity (earliest 2027-01-03, 14 days green after 2026-12-20)

Preconditions (all must hold, else do not start):
1. Sander has put the PQ identity in the new 1Password item `sops-age-pq-vdhinfra` plus an offline copy
   (named stop 4, one ask). Check: item exists (read-only `op item get`, exit code only).
2. A DR drill decrypts `kubernetes/main/bootstrap/sops-age.sops.yaml` with the **offline PQ copy only**.
3. `flux get ks -A --status-selector ready=false` shows 0; 0 `DecryptionFailed` events for 14 days.
4. `hack/ops/pqc-sops-offline-proof.sh` ends `failures=0`.

Steps (canary first, one change-log line each):
1. Record rollback source: `git rev-parse origin/main` and `kubectl -n flux-system get secret sops-age -o json` saved
   to `$HOME/.local/state/pqc-b3/sops-age.rollback.json`, a fixed directory outside the repo (`mkdir -p` it, `chmod 700`
   the directory, `chmod 600` the file, `umask 077` while writing; never printed). Hash the file, note the first 8
   characters. Delete the file (`rm -f`) as soon as the step 5 readback is green; keep it only while the readback runs.
2. Build the new keyring file with the PQ line only (mode 600, never printed). Check with `grep -c '^AGE-SECRET-KEY-PQ-1'`
   = 1 and `grep -c '^AGE-SECRET-KEY-1'` = 0.
3. Canary: a one-off Kustomization is **not** needed; the proof is that the PQ-only file decrypts all 29 repo files
   locally (`SOPS_AGE_KEY_FILE=<file> sops -d F >/dev/null`, exit 0 for 29 of 29).
4. Apply to the cluster with the normal path (`just main bootstrap secrets`, run by the runner that is allowed to,
   not by this agent). The Secret keeps the single key `age.agekey`.
5. Readback within 10 minutes: Secret has 1 line, 0 X25519; `flux reconcile ks cluster-apps` ends Ready; 0 Kustomizations
   not Ready; 0 `DecryptionFailed`; the next airmax backup commit carries `age1pq1` only.

Abort when: any Kustomization not Ready after 10 minutes, any `DecryptionFailed`, the local 29 of 29 check fails, or the
offline copy cannot be read.

Rollback (within the minute): re-apply the saved Secret JSON from step 1 after stripping the server-set fields
(`jq 'del(.metadata.resourceVersion,.metadata.uid,.metadata.creationTimestamp,.metadata.managedFields)' <file> |
kubectl apply --server-side -f -`; an apply with those fields fails with a conflict), reconcile, readback as in step 5. The X25519 identity stays in `config/age.key` and offline because history needs it.
After rollback nothing in git has to change (the files are PQ-only already).

## 4. Re-creating the B3 two-identity keyring (reference, only if the Secret is ever lost)

1. Build a two-line file from the workstation `config/age.key` (X25519 line plus PQ line), mode 600.
2. `kubectl apply` of a Secret `sops-age` with the single key `age.agekey` (decrypted via pipe, never to a terminal).
3. Readback: line count 2, `flux get ks -A --status-selector ready=false` 0, no `DecryptionFailed`.
4. Rollback: re-apply the Secret from the git revision before the change.
