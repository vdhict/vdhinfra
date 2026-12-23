#!/bin/bash
# Deploy the weekly residual check on the Mini (run ON the Mini from a checkout of vdhinfra, after the Argus review):
# copies to ~/pka-pqc-residual, runs both offline tests, loads the LaunchAgent. The repo stays the source.
set -e
SRC=$(cd "$(dirname "$0")" && pwd); OPS="$SRC/../ops"; DST=~/pka-pqc-residual
/usr/bin/python3 -I -m unittest discover -s "$SRC" -p 'test_pqc_residual_weekly.py'
bash "$OPS/test-pqc-residual-check.sh"
mkdir -p "$DST"; chmod 700 "$DST"
cp "$SRC"/pqc_residual_weekly.py "$SRC"/pqc_probe.py "$OPS"/pqc-residual-check.sh "$OPS"/pqc-residual-inventory.py \
   "$OPS"/pqc-residual-accepted.tsv "$DST"/
P=~/Library/LaunchAgents/com.sander.pka-pqc-residual.plist
launchctl bootout gui/$(id -u)/com.sander.pka-pqc-residual 2>/dev/null || true
cp "$SRC"/com.sander.pka-pqc-residual.plist "$P"; plutil -lint "$P"
launchctl bootstrap gui/$(id -u) "$P"; launchctl print gui/$(id -u)/com.sander.pka-pqc-residual | grep -E 'state|program' | head -3
