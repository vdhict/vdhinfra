#!/usr/bin/env bash
# Passkey Point release, cluster side (pp-release Job). Signs, attests, verifies and tags the three images a build
# stage pushed, with the repo's own scripts at the release commit (scripts/release/sign-images.sh, tag-release.ts);
# nothing here re-implements them. The cosign key comes from the ExternalSecret mount and the forge login from the
# registry Secret; neither is printed, written to a log or kept past the pod (emptyDir /tmp).
#
# env: COMMIT (sha or prefix), SUFFIX (e.g. 9e4cf41f), MODE (dry|release), SOURCE_TAG_SUFFIX ("-unverified" for a
# fresh build, "" for an existing release), STARTED, FINISHED (build window, ISO), PP_BUILDER (builder string for the
# provenance, optional).
# dry: everything except the two cosign writes (sign, attest) and the tag writes; verifies the signatures that exist.
set -euo pipefail
: "${COMMIT:?}" "${SUFFIX:?}" "${MODE:?}" "${STARTED:?}" "${FINISHED:?}"
SRC=${SOURCE_TAG_SUFFIX-}
case "$MODE" in dry|release) ;; *) echo "MODE must be dry or release" >&2; exit 64 ;; esac
[ "$MODE" = dry ] || [ "$SRC" = "-unverified" ] || { echo "release mode takes the -unverified staging tags only" >&2; exit 64; }
HOST=forge.bluejungle.net
REPO=$HOST/vdhict/passkey-point
T=/tmp/tools; mkdir -p "$T/bin" "$T/dry" "$T/shim"
dl() { # url sha256 out
  curl -fsSL --retry 3 -o "$3" "$1"; echo "$2  $3" | sha256sum -c - >/dev/null || { echo "checksum mismatch for $(basename "$3")" >&2; exit 1; }
}
dl https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64 \
   51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe "$T/bin/cosign"
dl https://github.com/google/go-containerregistry/releases/download/v0.22.1/go-containerregistry_Linux_x86_64.tar.gz \
   0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0 "$T/crane.tgz"
tar xzf "$T/crane.tgz" -C "$T/bin" crane; chmod 755 "$T/bin/cosign" "$T/bin/crane"
echo "tools: cosign $("$T/bin/cosign" version 2>&1 | sed -n 's/^GitVersion: *//p'), crane $("$T/bin/crane" version)"

export DOCKER_CONFIG=/registry REGISTRY_AUTH_FILE=/registry/config.json HOME=/tmp
export PATH="$T/shim:$T/bin:$PATH"
# Shims for the two tools the repo scripts call that this pod does not have: podman (version, manifest inspect) and op.
cat > "$T/shim/podman" <<'SH'
#!/usr/bin/env bash
case "$1 ${2-}" in
  "version --format") echo "${PP_BUILDER_PODMAN_VERSION:-unknown}" ;;
  "manifest inspect") exec crane manifest "$3" ;;
  *) echo "podman shim: only 'version --format' and 'manifest inspect'" >&2; exit 1 ;;
esac
SH
cat > "$T/shim/op" <<'SH'
#!/usr/bin/env bash
[ "$1" = read ] && case "$2" in
  op://home-infra/passkey-point-cosign/private-key) cat /cosign/private-key; exit 0 ;;
  op://home-infra/passkey-point-cosign/password) cat /cosign/password; exit 0 ;;
esac
echo "op shim: only the cosign read is supported" >&2; exit 1
SH
chmod 755 "$T/shim/podman" "$T/shim/op"
if [ "$MODE" = dry ]; then
  cat > "$T/dry/cosign" <<SH
#!/usr/bin/env bash
case "\$1" in sign|attest) echo "DRY RUN: cosign \$1 skipped"; exit 0 ;; esac
exec "$T/bin/cosign" "\$@"
SH
  chmod 755 "$T/dry/cosign"; export PATH="$T/dry:$PATH"
fi

# Source at the release commit, by the bot's code-read token (basic header from the registry login, not printed).
AUTH=$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync("/registry/config.json","utf8")).auths["forge.bluejungle.net"].auth)')
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="Authorization: Basic $AUTH"
W=/tmp/src; git init -q "$W"; git -C "$W" remote add origin "https://$HOST/VDHICT/passkey-point.git"
git -C "$W" fetch -q --depth=1 origin "$COMMIT"
FULL=$(git -C "$W" rev-parse FETCH_HEAD); git -C "$W" checkout -q --detach "$FULL"
unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0 AUTH
case "$FULL" in "$COMMIT"*) ;; *) echo "fetched $FULL is not $COMMIT" >&2; exit 1 ;; esac
echo "commit $FULL, mode $MODE"

refs=(); declare -A DIG
for t in api web roster; do
  d=$(crane digest "$REPO:$t-$SUFFIX$SRC")
  DIG[$t]=$d; refs+=("$t=$REPO@$d"); echo "$t $d"
done
export PP_BUILDER_PODMAN_VERSION=${PP_BUILDER_PODMAN_VERSION:-unknown}
cd "$W"
scripts/release/sign-images.sh "$FULL" "$SUFFIX" "$STARTED" "$FINISHED" "${refs[@]}"
if [ "$MODE" = release ]; then
  echo "== release tags, on the verified digests only"
  for t in api web roster; do node scripts/release/tag-release.ts "$REPO@${DIG[$t]}" "$t-$SUFFIX"; done
else
  echo "== dry run: the release tags are not written; reading them back"
  for t in api web roster; do
    cur=$(crane digest "$REPO:$t-$SUFFIX" 2>/dev/null || echo none)
    echo "$t tag $SUFFIX -> $cur ($([ "$cur" = "${DIG[$t]}" ] && echo same || echo differs))"
  done
fi
echo "DONE $MODE"
