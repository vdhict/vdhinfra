#!/bin/bash
# Deploy the probe on the Mini: copies this directory to ~/pka-pqc-probe and (re)loads the LaunchAgent. Run ON the Mini
# from a checkout of vdhinfra (any worktree). The repo stays the source; ~/pka-pqc-probe is a deployment copy.
set -e
SRC=$(cd "$(dirname "$0")" && pwd); DST=~/pka-pqc-probe
mkdir -p "$DST" ~/.local/state/pqc-probe/evidence
cp "$SRC"/pqc_probe.py "$SRC"/endpoints.tsv "$DST"/
chmod 700 "$DST"/pqc_probe.py
/usr/bin/python3 -I -m unittest discover -s "$SRC" -p 'test_pqc_probe.py' 2>&1 | grep -E '^(Ran|OK|FAILED)'
P=~/Library/LaunchAgents/com.sander.pka-pqc-probe.plist
launchctl bootout gui/$(id -u)/com.sander.pka-pqc-probe 2>/dev/null || true
cp "$SRC"/com.sander.pka-pqc-probe.plist "$P"; plutil -lint "$P"
launchctl bootstrap gui/$(id -u) "$P"; launchctl print gui/$(id -u)/com.sander.pka-pqc-probe | grep -E 'state|program' | head -3
