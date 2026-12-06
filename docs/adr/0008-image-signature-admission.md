# 0008: Cosign signature + SLSA provenance admission for lab-passkey, by sigstore policy-controller with a VAP digest pin

Status: proposed
Date: 2026-10-05
Decision-makers: user (via myPKA orchestrator), infra-ops, k8s-engineer, security-engineer
Design: `docs/design/image-signature-admission.md` (chg-2026-10-05-024)

## Context

INF-SC-07 asks us to enforce at admission that the Passkey Point lab images are signed with cosign and have SLSA provenance. There are three images, pinned by digest, in the private Forgejo registry `forge.bluejungle.net/vdhict/passkey-point`, and they are signed with a cosign key. The cluster has no signature admission controller today. The rule we learned today is that a failing admission webhook must never be able to block pods outside its scope. `lab-passkey` is created at LAB day 2 (ADR 0007). It is temporary, with teardown on 2026-10-29.

## Decision

We install **sigstore policy-controller** (vendor chart and image, v0.15.1 by digest, 2 replicas). Its webhooks only match namespaces labelled `policy.sigstore.dev/include=true`, with `failurePolicy: Fail`. A ValidatingAdmissionPolicy `sigstore-include-guard` limits that label to `lab-passkey` (plus a short-lived `sigstore-canary`), so no other namespace is ever sent to the webhook.

A `ClusterImagePolicy` requires two things:
- a signature by the cosign public key that is **pinned inline in vdhinfra by fingerprint**, copied once from `VDHICT/passkey-point@e973b91` and confirmed out of band;
- a provenance attestation with an exact predicate type and builder id.

A second in-process VAP `lab-passkey-image-pins` admits only the exact `repo@sha256:` digests listed in Git, which also rejects tag refs. Kyverno was not chosen because of its larger footprint, its dynamic cluster-wide webhooks, its 2026 advisory record (including a signature-verification bypass, GHSA-5cjf-wwfg-pj4c) and the pull-secret copy it needs. Kyverno is the fallback if pre-flight shows that policy-controller cannot read the signer's signature format. Heph owns this, it is high risk, and it must be live and tested before the Passkey Point pods start.

## Consequences

- **Enables:** cryptographic admission for the lab, with the same fail-closed scope pattern as the mypka VAPs. A webhook outage only stops new lab pods. Adding a tenant later is an explicit edit to the allowlist.
- **Constrains:** every image in `lab-passkey` must be listed in Git (the lab-probe vendor images get `static: pass` plus a digest pin). `kubectl debug` with unlisted images is refused there. A planned key rotation needs a two-key window, and a compromised key means an emergency removal plus the lab scaled to 0.
- **Owes:**
  - a post-render RBAC patch, so the controller cannot `get` Secrets cluster-wide;
  - management of the skew between chart 0.10.8 and app 0.15.1;
  - the pre-flight answers (signature format, tlog, predicate, builder id);
  - three fixture images from the signer for the negative tests;
  - CMDB entry `k8s.admission.policy-controller`.
- **Note:** policy-controller's last release is 2026-03. Its maintenance cadence goes in the monthly capability sweep.

## Related

ADR 0007 (LAB VLAN), `docs/design/lab-vlan.md` rev2. chg-2026-10-05-009 (`requested` events with the B1 digests and day-2 gate), chg-2026-10-05-003/004 (mypka VAP pattern), inc-2026-10-05-002. Memories `vendor-images-only`, `github-contents-api-truncates`, `flux-deploys-from-main`, `security-review-is-a-gate`, `test-evidence-required`.
