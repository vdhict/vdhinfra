# 0006 — Daily Atlas leaves uid 501: separate account now, in-cluster later, with a sealed break-glass

Status: proposed
Date: 2026-10-05
Decision-makers: user (Sander), Atlas, Argus, Daedalus
Supersedes (on acceptance of phase 1): 0005 (interim shared uid 501)

## Context

Atlas and myPKA share uid 501 on vdhmini01 (ar-003, ADR 0005, hard end date 2026-10-31). uid 501 can therefore rewrite Atlas's rules and change log. It also holds every credential Atlas uses: the age key, talosconfig, the admin kubeconfig, the GitHub App PEM, the HA token and the UniFi key. Sander suggested running Atlas in its own container in the cluster. Larry proposed scoped in-cluster rights plus an emergency Atlas on the Mini that is off by default. The full design is in `docs/design/atlas-in-cluster.md`.

Main-branch protection could not be confirmed on 2026-10-05: no rulesets, and most recent commits are unsigned. Without it, any credential that can push to `main` equals cluster-admin through Flux (ADR 0001).

## Decision

1. **Phase 1 (by 2026-10-31):** daily Atlas moves to a separate macOS account `atlas-bg`. All six credentials leave uid 501 and are rotated. This closes ar-003.
2. **Before any in-cluster Atlas:** a ruleset on `main` with CODEOWNERS on the break-glass paths and an `atlas-guard` required check on resource kinds.
3. **Phases 2–3:** daily Atlas runs in namespace `atlas`.
   - It has no cluster-admin, no Secret read, no age private key, no talosconfig and no 1Password access.
   - Its binding rules come from read-only managed settings rendered from `main`.
   - A dedicated GitHub App provides its identity.
   - The approval verifier is ported into `atlas-approval` with `--require-uv`.
4. `atlas-bg` then becomes **break-glass**. Its credentials are sealed to Sander's YubiKey, it runs nothing by default, and its first act is to scale in-cluster Atlas to 0. It owns the exhaustive break-glass list in the design doc, section 1.

## Consequences

- Enables: ar-003 closed on time. A scoped and attributable daily Atlas. A terminal behind Authelia, which ends the tmux attribution problem. Only Sander can change Atlas's rules.
- Constrains: daily Atlas cannot edit existing SOPS files, touch Talos, CNI, Ceph or Flux, or write to UniFi (phase 1 of B). Those go to break-glass or Sander. Atlas self-merges only PRs that are not owned by CODEOWNERS.
- We now owe: step 0 governance, ADR 0001 corrected if its mitigation is missing, an API spend cap and a cost measurement, the first `toFQDNs` policy in the estate, an external dead-man for whole-cluster outages, and a break-glass drill per quarter.
- Risk increases: a chicken-and-egg dependency. A cluster outage removes daily Atlas, and recovery needs Sander to unseal break-glass.

## Related

ADR 0001, ADR 0005, ar-003, ar-004 (FileVault off), chg-2026-09-23-005 (B1/B4), memories approval-verifier-no-uv, shared-terminal-attribution, cluster-access (talosctl Option C), vendor-images-only. Card tsk-2026-10-05-011, chg-2026-10-05-002.
