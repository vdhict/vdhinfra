# Passkey Point release on the cluster

AGR-087: releases run on the cluster. Card: tsk-2026-12-02-113 (follow-ups 2 and 3, 2026-12-21). Fixed fields only (public repo).

## Shape

| Stage | Where | What | Credentials |
|---|---|---|---|
| 1 build | vdhwslin01, user agent, rootless podman | `pp-release-build <full-sha> <suffix>`: multi-arch build of api, web, roster, list verification, push as `{target}-<suffix>-unverified` | forge bot `pka-release` (auth.json, mode 600); no signing key |
| 2 sign | cluster, namespace `pp-release`, Job from `hack/ops/pp-release-cluster.sh` | repo's own `sign-images.sh` (sign, attest SLSA v1, verify against `cosign.pub`), then `tag-release.ts` (release tags on the verified digests) | cosign key by ExternalSecret `pp-release-cosign` (1Password Connect, home-infra, passkey-point-cosign); registry login Secret `pp-release-registry` |

Run on the Mini: `~/bin/pp-release-cluster <commit> <suffix>` (log `~/pp-release-cluster-<suffix>.log`), or `--dry` to
re-check an existing release on the cluster without writing a signature or a tag. Sources of the wrappers:
`hack/ops/pp-release/` (copy `pp-release-cluster` to the Mini `~/bin`, `pp-release-build` to `~agent/bin` on vdhwslin01).
`~/bin/pp-release` (build and sign on vdhwslin01 with the key over ssh stdin) stays as the fallback.

## Why the build is not on the cluster

Measured 2026-12-21: all six nodes are amd64, Talos has user namespaces off (rootless buildah cannot start; the existing
`pp-ci` Job needs rootful podman on a tainted worker), and the images are multi-arch (arm64 needs qemu-user on a node,
a node-level change). kaniko builds one platform and runs as root. So stage 1 stays on vdhwslin01; what the cluster
holds is the trust step (key, signature, attestation, tag), which is the part AGR-087 is about. To move stage 1 too:
an arm64 worker or qemu binfmt on a dedicated node, then a rootful podman Job like pp-ci.

## Pod details

Image `node:24.24.0-bookworm` by digest, PSA restricted, read-only root, no ServiceAccount token. Tools downloaded by
the script with pinned sha256: cosign v3.1.7, crane v0.22.1. Shims for `podman` (version, manifest inspect via crane)
and `op` (reads the mounted key) so the repo scripts run unchanged. Egress: kube-dns, envoy-internal (forge) and
internet 443 (GitHub release assets); LAN, nodes and API server denied. The ConfigMap `pp-release-script` holds
`release.sh`; the Job is created per run and removed after 24 h.

## Proof (2026-12-21, chg-2026-12-21-906)

Dry run of 9e4cf41f on the cluster: key from the ExternalSecret matched `cosign.pub`, provenance generated, `cosign sign`
and `attest` skipped by the dry-run wrapper, then the existing signatures and SLSA provenance of all three digests verified
(OK: 3 images signed, provenance for 9e4cf41), release tags equal to the digests. Not yet run on the cluster: the two
cosign writes and the tag writes (identical code to the 9e4cf41f release, which ran them from vdhwslin01); the first real
release shows it. Both are idempotent.

## Registry token (pka-release)

Forgejo access tokens have no expiry field, so the expiry is the rotation: token name `pp-release-YYYYMMDD-HHMMSS`, 90 days.
Scopes write:package and read:repository; user `pka-release` in team release-write (packages write, code read, repo
passkey-point only). Rotate: `hack/ops/pp-release-token-rotate.sh` on the Mini (mints, checks against the registry,
updates vdhwslin01 auth.json and the Secret, deletes the older tokens). Current: issued 2026-12-21, rotate by 2027-03-21
(card tsk-2026-12-21-906). Leak: run the script at once. The script needs cluster write rights (exec in `devtools`,
apply in `pp-release`), so it runs from a team session that has them, not from an unattended round. It checks vdhwslin01
before it mints; a failure before the auth.json write starts deletes the new token again; after any failure, run it
again.
Test without touching anything: `bash hack/ops/test-pp-release-token-rotate.sh`.

The Secret `pp-release-registry` is made by that script, not by ExternalSecret: there is no 1Password item for the token yet and
the team's unattended 1Password helper only creates items, it cannot store a rotated value. When item `forgejo-pka-release` (field `token`, a dockerconfigjson) exists, use
`externalsecret-registry.yaml.example` in the app directory and drop the `kubectl apply` line of the script.

## E2E harness image (wq-454, 2026-12-21)

The E2E harness image (`e2e/Containerfile`, not one of the repo release targets) takes the same two stages, as its own pair:

| Stage | Where | What |
|---|---|---|
| 1 build | vdhwslin01, user agent | `hack/ops/pp-release/pp-e2e-build <git-dir> <full-commit> <evidence-dir> --push` (copy to `~agent/bin`, with `hack/ops/pp-e2e-grype-gate.sh`): builds amd64 and arm64, syft and grype per child, **the CVE gate**, the ar-015 C4 ldd line, pushes `forge.bluejungle.net/vdhict/passkey-point-e2e:e2e-<short>-unverified`. Bot `pka-release`, no key. |
| 2 sign | cluster, namespace `pp-release` | `hack/ops/pp-e2e-release-cluster.sh <index-digest> <full-commit> <tools-ref> <base-ref> e2e-<short> release` runs `e2e-sign.sh` from the same ConfigMap: staged tag equals the digest, both children carry the commit and base labels, sign `--recursive`, attest SLSA v1, verify index, children and provenance subject, then tag `e2e-<short>`. |

**The gate (`hack/ops/pp-e2e-grype-gate.sh`, test `test-pp-e2e-grype-gate.sh`).** A Critical, or a High with a fix, refuses.
An exception row names the four hit fields, the full source commit and an expiry date; its table is empty. Why: the earlier
gate (block in `chg-2026-10-21-012-e2e-aee4e84-build-sign.sh`) excepted by the four hit fields only, so a later build on
the same Debian base passed the Critical libxml2 finding (CVE-2026-6653) that ar-015 covers for two digests only; e2e image
373d5eb (index 6f82286d) went through that way and was never pushed to a pin. The test fails on that input (and on a row
for another commit, an expired row, a stale grype DB) and the witness section shows the old gate passing it. A new
exception row goes in together with its accepted-risk line and an Argus ruling for that commit, never before.
The gate also refuses a result that does not belong to the image (Argus review 2026-12-21): no detected distro (an empty or
unrelated scan), a source revision label that is not the commit, a manifest digest other than the arch child the build
listed (`GATE_EXPECT_DIGEST`, set by `pp-e2e-build` from the list), a DB older than 5 days to the second, and a malformed
exception row (expiry must be YYYY-MM-DD, commit 40-hex).

**Why the new image needs no exception.** The base is the current node 24 trixie-slim, and the Containerfile purges
`libxml2`, `libllvm19`, `mesa-libgallium` (GPU path) and `perl-base` after the Playwright install: the only packages that
carry Critical findings without a fix, none linked by `chrome-headless-shell` (ldd line in the build record, both
arches). Headless Chromium smoke test on amd64: page, text, screenshot. arm64 cannot run a browser under qemu-user
(measured: crash at newPage on the amd64 builder); ldd is the check there, and the cluster is amd64.
