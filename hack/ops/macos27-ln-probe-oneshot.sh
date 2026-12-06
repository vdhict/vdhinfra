#!/bin/bash
# chg-2026-11-28-103 (wq-176, Argus G2): run macos27-ln-probe.sh once under launchd (gui/501), so the probe has a
# launchd parent like the night jobs, then remove the transient job from launchd again (bootout; the plist is
# written to a scratch dir, never to ~/Library/LaunchAgents, so nothing persists across login).
# Touches no existing job.   usage: macos27-ln-probe-oneshot.sh <outfile>
set -euo pipefail
OUT=${1:?usage: $0 <outfile>}
LABEL=net.vdhict.macos27-ln-probe
PROBE=/Users/sheijden/Code/homelab-migration/vdhinfra/hack/ops/macos27-ln-probe.sh
D=$(mktemp -d "${TMPDIR:-/tmp}/ln-probe.XXXXXX"); P="$D/$LABEL.plist"
launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && { echo "ABORT: $LABEL already loaded" >&2; exit 2; }
cat > "$P" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$LABEL</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$PROBE</string><string>$OUT</string></array>
<key>RunAtLoad</key><true/>
<key>StandardErrorPath</key><string>$D/stderr.log</string>
</dict></plist>
EOF
plutil -lint "$P" >/dev/null
launchctl bootstrap "gui/$(id -u)" "$P"
for _ in $(seq 30); do grep -q '^rc=' "$OUT" 2>/dev/null && break; sleep 1; done
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 && echo "WARN: $LABEL still loaded" >&2
grep -q '^rc=0' "$OUT"
