#!/usr/bin/env bash
# Passkey Point E2E harness image, cluster side (pp-release Job, wq-454 / tsk-2026-11-17-110). Signs, attests, verifies
# and tags the multi-arch image a build stage pushed as forge.bluejungle.net/vdhict/passkey-point-e2e:<SRC_TAG>. Same trust
# model as release.sh (the cosign key arrives by ExternalSecret and never leaves the pod), for the one component the repo
# release scripts do not know (their TARGETS are api, web, roster, papi-mock).
#
# env: DIGEST (sha256:... of the pushed index), SUFFIX (tag after verify, e.g. e2e-6efcbe2), SRC_TAG (staging tag, e.g.
# e2e-6efcbe2-unverified), COMMIT (full 40-hex source commit of the image), BASE (docker.io/library/node@sha256:...),
# TOOLS_REF (a commit on the forge main of passkey-point: cosign.pub and the no-tlog signing config come from it),
# MODE (dry|release), STARTED, FINISHED, PP_BUILDER_PODMAN_VERSION.
# Refuses unless: the staging tag is that digest; the index has exactly linux/amd64 and linux/arm64; every child carries
# org.opencontainers.image.revision = COMMIT and the base digest label = BASE; cosign.pub has the out-of-band DER hash;
# the signing config is the pinned file; the cluster key matches cosign.pub.
# dry: everything except sign, attest and tag; verifies what exists.
set -euo pipefail
: "${DIGEST:?}" "${SUFFIX:?}" "${SRC_TAG:?}" "${COMMIT:?}" "${BASE:?}" "${TOOLS_REF:?}" "${MODE:?}" "${STARTED:?}" "${FINISHED:?}"
case "$MODE" in dry|release) ;; *) echo "MODE must be dry or release" >&2; exit 64 ;; esac
[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ && "$COMMIT" =~ ^[0-9a-f]{40}$ && "$TOOLS_REF" =~ ^[0-9a-f]{40}$ ]] || { echo "digest, commit and tools ref must be full hex" >&2; exit 64; }
[[ "$BASE" =~ ^docker\.io/library/node@sha256:[0-9a-f]{64}$ ]] || { echo "BASE must be docker.io/library/node@sha256:<hex>" >&2; exit 64; }
HOST=forge.bluejungle.net
REPO=$HOST/vdhict/passkey-point-e2e
OOB_DER_SHA=6ad2a90a972cf633d34ac03640220cf0790d59e1e0e238294fa2760d31ad66e9   # product cosign public key, DER (ar-014)
CFG_SHA=6a7a661ba892f8ef2fad0929704287187b4dc302ae07176f524669d1d98e4912       # F3: pinned no-tlog signing config
T=/tmp/tools; mkdir -p "$T/bin" "$T/dry"
dl() { curl -fsSL --retry 3 -o "$3" "$1"; echo "$2  $3" | sha256sum -c - >/dev/null || { echo "checksum mismatch for $(basename "$3")" >&2; exit 1; }; }
dl https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64 \
   51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe "$T/bin/cosign"
dl https://github.com/google/go-containerregistry/releases/download/v0.22.1/go-containerregistry_Linux_x86_64.tar.gz \
   0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0 "$T/crane.tgz"
tar xzf "$T/crane.tgz" -C "$T/bin" crane; chmod 755 "$T/bin/cosign" "$T/bin/crane"
echo "tools: cosign $("$T/bin/cosign" version 2>&1 | sed -n 's/^GitVersion: *//p'), crane $("$T/bin/crane" version)"
export DOCKER_CONFIG=/registry REGISTRY_AUTH_FILE=/registry/config.json HOME=/tmp PATH="$T/bin:$PATH"
if [ "$MODE" = dry ]; then
  printf '#!/usr/bin/env bash\ncase "$1" in sign|attest) echo "DRY RUN: cosign $1 skipped"; exit 0 ;; esac\nexec %s/bin/cosign "$@"\n' "$T" > "$T/dry/cosign"
  chmod 755 "$T/dry/cosign"; export PATH="$T/dry:$PATH"
fi

# cosign.pub and the signing config from the forge main (bot code-read token, basic header from the registry login, not printed)
AUTH=$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync("/registry/config.json","utf8")).auths["forge.bluejungle.net"].auth)')
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: Basic $AUTH"
W=/tmp/src; git init -q "$W"; git -C "$W" remote add origin "https://$HOST/VDHICT/passkey-point.git"
git -C "$W" fetch -q --depth=1 origin "$TOOLS_REF"; git -C "$W" checkout -q --detach FETCH_HEAD
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0 AUTH
PUB=$W/cosign.pub; CFG=$W/scripts/release/signing-config.no-tlog.json
[ "$(openssl pkey -pubin -in "$PUB" -outform DER | sha256sum | cut -d' ' -f1)" = "$OOB_DER_SHA" ] || { echo "cosign.pub DER hash is not the pinned one; refusing" >&2; exit 1; }
[ "$(sha256sum "$CFG" | cut -d' ' -f1)" = "$CFG_SHA" ] || { echo "F3: signing config is not the pinned file; refusing" >&2; exit 1; }
echo "tools ref $TOOLS_REF: cosign.pub DER hash and signing config match the pins"

echo "== the staged image is the one the build recorded"
[ "$(crane digest "$REPO:$SRC_TAG")" = "$DIGEST" ] || { echo "$REPO:$SRC_TAG is not $DIGEST; refusing" >&2; exit 1; }
crane manifest "$REPO@$DIGEST" > /tmp/index.json
node - "$REPO" "$COMMIT" "$BASE" <<'JS'
const { execFileSync } = require('node:child_process'); const fs = require('node:fs');
const [repo, commit, base] = process.argv.slice(2);
const idx = JSON.parse(fs.readFileSync('/tmp/index.json', 'utf8'));
const ms = idx.manifests ?? [];
const plats = ms.map((m) => `${m.platform?.os}/${m.platform?.architecture}`).sort();
if (JSON.stringify(plats) !== JSON.stringify(['linux/amd64', 'linux/arm64'])) throw new Error(`index platforms ${plats}`);
for (const m of ms) {
  const cfg = JSON.parse(execFileSync('crane', ['config', `${repo}@${m.digest}`], { encoding: 'utf8' }));
  const l = cfg.config?.Labels ?? {};
  if (l['org.opencontainers.image.revision'] !== commit) throw new Error(`${m.platform.architecture}: revision label ${l['org.opencontainers.image.revision']}`);
  if (`docker.io/library/node@${l['org.opencontainers.image.base.digest']}` !== base) throw new Error(`${m.platform.architecture}: base digest label`);
  if (l['org.opencontainers.image.title'] !== 'passkey-point-e2e') throw new Error('title label');
  console.log(`child ${m.platform.architecture} ${m.digest.slice(0, 19)} revision and base labels match`);
}
JS

echo "== provenance (SLSA v1, same shape as scripts/release/provenance.ts, component e2e)"
BUILDER="podman ${PP_BUILDER_PODMAN_VERSION:-unknown} on linux/x86_64 (vdhwslin01 pp-e2e-build), signed by the pp-release Job on the cluster"
node - "$COMMIT" "$SUFFIX" "$BASE" "$STARTED" "$FINISHED" "$BUILDER" > /tmp/prov.json <<'JS'
const [commit, suffix, base, started, finished, builder] = process.argv.slice(2);
const hex = /@sha256:([0-9a-f]{64})$/.exec(base)[1];
const url = 'https://forge.bluejungle.net/VDHICT/passkey-point';
process.stdout.write(JSON.stringify({
  buildDefinition: {
    buildType: `${url}/e2e/Containerfile@v1`,
    externalParameters: { target: 'e2e', commit, tagSuffix: suffix, platforms: ['linux/amd64', 'linux/arm64'] },
    internalParameters: {},
    resolvedDependencies: [
      { uri: `git+${url}@${commit}`, digest: { gitCommit: commit } },
      { uri: 'pkg:docker/library/node', name: base, digest: { sha256: hex } },
    ],
  },
  runDetails: { builder: { id: `${url}/e2e/Containerfile (${builder})` }, metadata: { invocationId: `${commit.slice(0, 7)}-${suffix}-e2e`, startedOn: started, finishedOn: finished } },
}));
JS

PP_KEY=$(cat /cosign/private-key); PP_PW=$(cat /cosign/password)   # not exported
signer() { COSIGN_PRIVATE_KEY="$PP_KEY" COSIGN_PASSWORD="$PP_PW" cosign "$@"; }
signer public-key --key env://COSIGN_PRIVATE_KEY > /tmp/derived.pub
cmp -s <(grep -v '^-----' /tmp/derived.pub) <(grep -v '^-----' "$PUB") || { echo "the cluster key does not match cosign.pub; refusing to sign" >&2; exit 1; }
echo "cluster key matches cosign.pub"
REF=$REPO@$DIGEST
signer sign --yes --recursive --key env://COSIGN_PRIVATE_KEY --signing-config "$CFG" "$REF"
signer attest --yes --key env://COSIGN_PRIVATE_KEY --signing-config "$CFG" --type slsaprovenance1 --predicate /tmp/prov.json "$REF"
unset PP_KEY PP_PW

echo "== verify what the registry serves (index, every child, the provenance subject)"
cosign verify --key "$PUB" --insecure-ignore-tlog "$REF" >/dev/null && echo "index signature OK"
for d in $(node -e 'for (const m of JSON.parse(require("fs").readFileSync("/tmp/index.json","utf8")).manifests) console.log(m.digest)'); do
  cosign verify --key "$PUB" --insecure-ignore-tlog "$REPO@$d" >/dev/null && echo "child ${d:0:19} signature OK"
done
cosign verify-attestation --key "$PUB" --insecure-ignore-tlog --type slsaprovenance1 "$REF" 2>/dev/null | head -1 > /tmp/dsse.json
node - "$DIGEST" "$COMMIT" <<'JS'
const [digest, commit] = process.argv.slice(2);
const env = JSON.parse(require('node:fs').readFileSync('/tmp/dsse.json', 'utf8'));
const st = JSON.parse(Buffer.from(env.payload, 'base64').toString());
if (st.subject?.[0]?.digest?.sha256 !== digest.replace('sha256:', '')) throw new Error('provenance subject is not the index digest');
if (st.predicate?.buildDefinition?.externalParameters?.commit !== commit) throw new Error('provenance commit differs');
console.log(`provenance OK: subject ${digest.slice(0, 19)}, commit ${commit.slice(0, 7)}, component ${st.predicate.buildDefinition.externalParameters.target}`);
JS

if [ "$MODE" = release ]; then
  echo "== release tag, on the verified digest only"
  crane tag "$REF" "$SUFFIX"
  [ "$(crane digest "$REPO:$SUFFIX")" = "$DIGEST" ] && echo "tag $SUFFIX -> $DIGEST"
else
  cur=$(crane digest "$REPO:$SUFFIX" 2>/dev/null || echo none)
  echo "== dry run: tag not written; $SUFFIX -> $cur ($([ "$cur" = "$DIGEST" ] && echo same || echo differs))"
fi
echo "DONE $MODE"
