#!/usr/bin/env bash
# Installs the vdhwslin01 waker on vdhmini01 from a commit ON origin/main to a fixed
# path outside any checkout (Argus B4, chg-2026-10-05-031). Never from a working tree.
#
#   install-waker.sh <commit> [--load]
#
# - fetches origin, refuses unless <commit> is an ancestor of origin/main;
# - writes the waker exactly as stored at <commit> (git show, not the working tree)
#   to ~/.local/libexec/vdhwslin01-waker/vdhwslin01-waker.py, mode 0555;
# - wq-151 (Argus P1-P5): KUBECTL=/abs/path and KUBECTL_VERSION=vX.Y.Z must be set explicitly (a mise shim fails under
#   ssh and is refused). The binary is hashed BEFORE anything runs it and must equal the official dl.k8s.io release
#   checksum of that version; it is then COPIED to ~/.local/libexec/vdhwslin01-waker/kubectl (0555), so a mise prune or
#   a Renovate bump cannot break the waker, and it must report that version;
# - everything is built and verified in a staging directory first; nothing live changes before that is green;
# - pins the waker sha256, the copied kubectl, its sha256 and the absolute change log into the
#   launchd plist (ProgramArguments), so the waker self-checks at every start;
# - records commit, sha, kubectl version, kubectl sha and installed_utc in
#   ~/.local/libexec/vdhwslin01-waker/INSTALLED (0444);
# - a LOADED job requires --load (its plist pins the old files); then, only when the waker log ends in action=none and
#   no waker process runs: launchctl bootout, swap the staged files in, bootstrap, then mini/waker-readback.sh (state,
#   last exit 0, a fresh plain jobs-query line, INSTALLED sha equal to the files, plist pins, --queue-json ok).
#   Without --load and with the job not loaded nothing is loaded.
# Rollback: launchctl bootout gui/$(id -u)/net.vdhict.vdhwslin01-waker; move the
# plist out of ~/Library/LaunchAgents to ~/Library/LaunchAgents.retired/; the previous plist is kept as
# net.vdhict.vdhwslin01-waker.plist.prev next to the waker, and the old mise kubectl path stays on disk
# (mise keeps its versions) for a hand rollback.
# Paths can be redirected for tests: WAKER_HOME (default $HOME), REPO, KUBECTL_SHA_URL, WAKER_LOG.
set -euo pipefail
commit="${1:?commit on origin/main}"; load=0; [[ "${2:-}" == --load ]] && load=1
REPO="${REPO:-/Users/sheijden/Code/homelab-migration/vdhinfra}"
H="${WAKER_HOME:-$HOME}"
DEST="$H/.local/libexec/vdhwslin01-waker"
# The plist is generated NEXT TO the waker; it goes into ~/Library/LaunchAgents only with --load,
# because launchd loads every plist in that folder at the next login (no accidental go-live).
PL="$DEST/net.vdhict.vdhwslin01-waker.plist"; LA="$H/Library/LaunchAgents/net.vdhict.vdhwslin01-waker.plist"
SRC=hack/forgejo-runner/vdhwslin01/mini/vdhwslin01-waker.py
KUBECTL_SRC="${KUBECTL:-}"
KUBECTL_VERSION="${KUBECTL_VERSION:-}"
WAKER_LOG="${WAKER_LOG:-$H/Library/Logs/vdhwslin01-waker.log}"
LABEL="net.vdhict.vdhwslin01-waker"; DOM="gui/$(id -u)"
# The waker appends to the ops-log SPOOL, not a checkout (2026-12-07); net.vdhict.opslog-spool-drain moves the
# lines to main (hack/ops/opslog.sh drain-spool). The path must end in /ops/changes.jsonl and exist.
CHANGES="${CHANGES:-$H/.local/state/opslog-spool/ops/changes.jsonl}"
die() { echo "install-waker: $*" >&2; exit 2; }

# ---- 1. validate everything and stage the new files; nothing live is touched until step 3 ------------------------
[[ "$KUBECTL_SRC" == /* && -f "$KUBECTL_SRC" && -x "$KUBECTL_SRC" ]] || die "set KUBECTL=/abs/path of a real kubectl binary (no default, P2)"
[[ "$KUBECTL_SRC" != */shims/* ]] || die "$KUBECTL_SRC is a mise shim; it fails under ssh (No version is set for shim). Use the installs/ path"
[[ "$KUBECTL_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "set KUBECTL_VERSION=vX.Y.Z (the release the binary must be; nothing is executed before its hash is verified)"
karch="$(uname -m)"; [[ "$karch" == arm64 ]] || karch=amd64
sha_url="https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/darwin/${karch}/kubectl.sha256"
# Tests only: a file:// URL replaces the download. Never http(s), so no other download source exists.
[[ "${KUBECTL_SHA_URL:-}" != file://* ]] || sha_url="$KUBECTL_SHA_URL"
ksha="$(shasum -a 256 "$KUBECTL_SRC" | cut -d' ' -f1)"
official="$(curl -fsSL -m 30 "$sha_url" | tr -d '[:space:]' | cut -c1-64)" || die "cannot read the official kubectl checksum from $sha_url"
[[ "$official" =~ ^[0-9a-f]{64}$ ]] || die "official kubectl checksum from $sha_url is not a sha256"
[[ "$ksha" == "$official" ]] || die "kubectl sha256 ${ksha:0:16} differs from the official $KUBECTL_VERSION release ${official:0:16}; refusing"
[[ -f "$CHANGES" ]] || die "$CHANGES missing"
git -C "$REPO" fetch -q origin main
full="$(git -C "$REPO" rev-parse --verify "${commit}^{commit}")" || die "unknown commit $commit"
git -C "$REPO" merge-base --is-ancestor "$full" origin/main || die "$full is not on origin/main; refusing"

umask 022
mkdir -p "$DEST"
STAGE="$(mktemp -d "$DEST/.stage.XXXXXX")"; trap 'rm -rf "$STAGE"' EXIT
cp "$KUBECTL_SRC" "$STAGE/kubectl"; chmod 0555 "$STAGE/kubectl"
[[ "$(shasum -a 256 "$STAGE/kubectl" | cut -d' ' -f1)" == "$official" ]] || die "staged kubectl copy differs from the official checksum"
reported="$("$STAGE/kubectl" version --client -o json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["clientVersion"]["gitVersion"])')" || die "the staged kubectl does not run version --client"
[[ "$reported" == "$KUBECTL_VERSION" ]] || die "kubectl reports $reported, expected $KUBECTL_VERSION"
git -C "$REPO" show "${full}:${SRC}" > "$STAGE/vdhwslin01-waker.py"; chmod 0555 "$STAGE/vdhwslin01-waker.py"
sha="$(shasum -a 256 "$STAGE/vdhwslin01-waker.py" | cut -d' ' -f1)"
[[ "$sha" == "$(git -C "$REPO" show "${full}:${SRC}" | shasum -a 256 | cut -d' ' -f1)" ]] || die "staged waker differs from $full"
KUBECTL="$DEST/kubectl"
cat > "$STAGE/plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- chg-2026-10-05-031 vdhwslin01 waker; generated by install-waker.sh from ${full} -->
<plist version="1.0">
<dict>
  <key>Label</key><string>${LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/python3</string><string>-I</string>
    <string>${DEST}/vdhwslin01-waker.py</string>
    <string>--expect-sha256</string><string>${sha}</string>
    <string>--kubectl</string><string>${KUBECTL}</string>
    <string>--kubectl-sha256</string><string>${official}</string>
    <string>--changes-log</string><string>${CHANGES}</string>
  </array>
  <key>StartInterval</key><integer>120</integer>
  <key>RunAtLoad</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>${H}/Library/Logs/vdhwslin01-waker.log</string>
  <key>StandardErrorPath</key><string>${H}/Library/Logs/vdhwslin01-waker.log</string>
</dict>
</plist>
PLIST
plutil -lint "$STAGE/plist" >/dev/null
printf 'commit=%s\nsha256=%s\nkubectl=%s\nkubectl_sha256=%s\nkubectl_version=%s\nchanges_log=%s\ninstalled_utc=%s\n' \
  "$full" "$sha" "$KUBECTL" "$official" "$KUBECTL_VERSION" "$CHANGES" "$(date -u +%FT%TZ)" > "$STAGE/INSTALLED"
chmod 0444 "$STAGE/INSTALLED"

# ---- 2. the job: a loaded job needs --load (its plist pins the old sha), and only while nothing is happening ----------
loaded=0; launchctl print "$DOM/$LABEL" >/dev/null 2>&1 && loaded=1
if (( loaded && ! load )); then
  die "$LABEL is loaded and its plist pins the old files; installing without --load would make every run fail its self-check. Re-run with --load"
fi
if (( loaded )); then
  last="$(tail -n 1 "$WAKER_LOG" 2>/dev/null || true)"
  [[ "$last" == *"action=none"* ]] || die "waker log does not end in action=none (a wake may be in progress); nothing changed. Last: ${last:0:120}"
  pgrep -f "$DEST/vdhwslin01-waker.py" >/dev/null 2>&1 && prc=0 || prc=$?
  [[ "$prc" == 1 ]] || die "a waker run is active (pgrep rc $prc); nothing changed"
  launchctl bootout "$DOM/$LABEL"
fi

# ---- 3. swap in the staged files (the job is not loaded, or was never loaded) ----------------------------------------
recover() { echo "install-waker: FAILED after the job was booted out. Recover: re-run this installer with --load, or restore $PL.prev and bootstrap it. Files in $DEST may be new." >&2; }
(( loaded )) && trap 'recover; rm -rf "$STAGE"' ERR
[[ ! -e "$PL" ]] || cp -f "$PL" "$PL.prev"
mv -f "$STAGE/kubectl" "$KUBECTL"
mv -f "$STAGE/vdhwslin01-waker.py" "$DEST/vdhwslin01-waker.py"
mv -f "$STAGE/plist" "$PL"
mv -f "$STAGE/INSTALLED" "$DEST/INSTALLED"
echo "installed $DEST/vdhwslin01-waker.py sha256 $sha from $full; kubectl $KUBECTL_VERSION copy sha256 ${official:0:16} at $KUBECTL; plist $PL (not in LaunchAgents unless --load)"
if (( load )); then
  mkdir -p "$(dirname "$LA")"; cp -f "$PL" "$LA"
  launchctl bootstrap "$DOM" "$LA"
  launchctl print "$DOM/$LABEL" | grep -E 'state|run interval' || true
  H="$H" WAKER_LOG="$WAKER_LOG" "$(cd "$(dirname "$0")" && pwd)/waker-readback.sh" "$full"
fi
