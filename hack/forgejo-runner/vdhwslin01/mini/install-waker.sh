#!/usr/bin/env bash
# Installs the vdhwslin01 waker on vdhmini01 from a commit ON origin/main to a fixed
# path outside any checkout (Argus B4, chg-2026-10-05-031). Never from a working tree.
#
#   install-waker.sh <commit> [--load]
#
# - fetches origin, refuses unless <commit> is an ancestor of origin/main;
# - writes the waker exactly as stored at <commit> (git show, not the working tree)
#   to ~/.local/libexec/vdhwslin01-waker/vdhwslin01-waker.py, mode 0555;
# - wq-151 (Argus P1-P5): KUBECTL=/abs/path must be set explicitly (a mise shim fails under ssh and
#   is refused). The binary is COPIED to ~/.local/libexec/vdhwslin01-waker/kubectl (0555), so a mise
#   prune or a Renovate bump cannot break the waker, and its sha256 must equal the official release
#   checksum of its version (dl.k8s.io, or KUBECTL_SHA_URL for tests), never only what mise had;
# - pins the waker sha256, the copied kubectl, its sha256 and the absolute change log into the
#   launchd plist (ProgramArguments), so the waker self-checks at every start;
# - records commit, sha, kubectl version, kubectl sha and installed_utc in
#   ~/.local/libexec/vdhwslin01-waker/INSTALLED (0444);
# - --load: only when the waker log shows action=none and no waker run is active: launchctl bootout
#   (when loaded), then bootstrap, then mini/waker-readback.sh (state, last exit 0, a fresh log line
#   with a plain jobs query, INSTALLED sha == file sha, plist holds the pinned path). Without --load
#   nothing is loaded.
# Rollback: launchctl bootout gui/$(id -u)/net.vdhict.vdhwslin01-waker; move the
# plist out of ~/Library/LaunchAgents to ~/Library/LaunchAgents.retired/; the previous plist is kept as
# net.vdhict.vdhwslin01-waker.plist.prev next to the waker, and the old mise kubectl path stays on disk
# (mise keeps 1.36.2) for a hand rollback.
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
WAKER_LOG="${WAKER_LOG:-$H/Library/Logs/vdhwslin01-waker.log}"
# The waker appends to the ops-log SPOOL, not a checkout (2026-12-07); net.vdhict.opslog-spool-drain moves the
# lines to main (hack/ops/opslog.sh drain-spool). The path must end in /ops/changes.jsonl and exist.
CHANGES="${CHANGES:-$H/.local/state/opslog-spool/ops/changes.jsonl}"
die() { echo "install-waker: $*" >&2; exit 2; }

[[ "$KUBECTL_SRC" == /* && -f "$KUBECTL_SRC" && -x "$KUBECTL_SRC" ]] || die "set KUBECTL=/abs/path of a real kubectl binary (no default, P2)"
[[ "$KUBECTL_SRC" != */shims/* ]] || die "$KUBECTL_SRC is a mise shim; it fails under ssh (No version is set for shim). Use the installs/ path"
kver="$("$KUBECTL_SRC" version --client -o json 2>/dev/null | python3 -c 'import json,sys,re; v=json.load(sys.stdin)["clientVersion"]["gitVersion"]; assert re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",v); print(v)')" \
  || die "$KUBECTL_SRC does not run kubectl version --client"
karch="$(uname -m)"; [[ "$karch" == arm64 ]] || karch=amd64
KUBECTL_SHA_URL="${KUBECTL_SHA_URL:-https://dl.k8s.io/release/${kver}/bin/darwin/${karch}/kubectl.sha256}"
ksha="$(shasum -a 256 "$KUBECTL_SRC" | cut -d' ' -f1)"
official="$(curl -fsS -m 30 "$KUBECTL_SHA_URL" | tr -d '[:space:]' | cut -c1-64)" || die "cannot read the official kubectl checksum from $KUBECTL_SHA_URL"
[[ "$official" =~ ^[0-9a-f]{64}$ ]] || die "official kubectl checksum from $KUBECTL_SHA_URL is not a sha256"
[[ "$ksha" == "$official" ]] || die "kubectl sha256 ${ksha:0:16} differs from the official $kver release ${official:0:16}; refusing"
KUBECTL="$H/.local/libexec/vdhwslin01-waker/kubectl"
[[ -f "$CHANGES" ]] || die "$CHANGES missing"
git -C "$REPO" fetch -q origin main
full="$(git -C "$REPO" rev-parse --verify "${commit}^{commit}")" || die "unknown commit $commit"
git -C "$REPO" merge-base --is-ancestor "$full" origin/main || die "$full is not on origin/main; refusing"

umask 022
mkdir -p "$DEST"
tmp="$DEST/.vdhwslin01-waker.py.new"
git -C "$REPO" show "${full}:${SRC}" > "$tmp"
chmod 0555 "$tmp"; mv -f "$tmp" "$DEST/vdhwslin01-waker.py"
sha="$(shasum -a 256 "$DEST/vdhwslin01-waker.py" | cut -d' ' -f1)"
[[ "$sha" == "$(git -C "$REPO" show "${full}:${SRC}" | shasum -a 256 | cut -d' ' -f1)" ]] || die "installed copy differs from $full"

ktmp="$DEST/.kubectl.new"
cp -f "$KUBECTL_SRC" "$ktmp"; chmod 0555 "$ktmp"; mv -f "$ktmp" "$KUBECTL"
[[ "$(shasum -a 256 "$KUBECTL" | cut -d' ' -f1)" == "$official" ]] || die "installed kubectl copy differs from the official checksum"
"$KUBECTL" version --client >/dev/null 2>&1 || die "installed kubectl copy does not run"
[[ ! -e "$PL" ]] || cp -f "$PL" "$PL.prev"

cat > "$PL.new" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- chg-2026-10-05-031 vdhwslin01 waker; generated by install-waker.sh from ${full} -->
<plist version="1.0">
<dict>
  <key>Label</key><string>net.vdhict.vdhwslin01-waker</string>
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
EOF
plutil -lint "$PL.new" >/dev/null
mv -f "$PL.new" "$PL"
[[ ! -e "$DEST/INSTALLED" ]] || chmod 0644 "$DEST/INSTALLED"
printf 'commit=%s\nsha256=%s\nkubectl=%s\nkubectl_sha256=%s\nkubectl_version=%s\nchanges_log=%s\ninstalled_utc=%s\n' "$full" "$sha" "$KUBECTL" "$official" "$kver" "$CHANGES" "$(date -u +%FT%TZ)" > "$DEST/INSTALLED"
chmod 0444 "$DEST/INSTALLED"
echo "installed $DEST/vdhwslin01-waker.py sha256 $sha from $full; kubectl $kver copy sha256 ${official:0:16} at $KUBECTL; plist $PL (not in LaunchAgents, not loaded)"
if (( load )); then
  # P4: bootout first (a bootstrap on a loaded label fails under set -e after the files are replaced),
  # and only while nothing is happening: last log line action=none and no waker run active.
  label="net.vdhict.vdhwslin01-waker"; dom="gui/$(id -u)"
  if launchctl print "$dom/$label" >/dev/null 2>&1; then
    last="$(tail -n 1 "$WAKER_LOG" 2>/dev/null || true)"
    [[ "$last" == *"action=none"* ]] || die "waker log does not end in action=none (a wake may be in progress); not booting out. Last: ${last:0:120}"
    if pgrep -f "$DEST/vdhwslin01-waker.py" >/dev/null 2>&1; then die "a waker run is active; not booting out"; fi
    launchctl bootout "$dom/$label"
  fi
  mkdir -p "$(dirname "$LA")"; cp -f "$PL" "$LA"
  launchctl bootstrap "$dom" "$LA"
  launchctl print "$dom/$label" | grep -E 'state|run interval' || true
  H="$H" WAKER_LOG="$WAKER_LOG" "$(cd "$(dirname "$0")" && pwd)/waker-readback.sh" "$full"
fi
