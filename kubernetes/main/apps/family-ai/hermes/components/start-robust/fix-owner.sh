#!/bin/sh
# initContainer fix-owner (root, only CHOWN/DAC_OVERRIDE/FOWNER): give files under /opt/data/installs and every
# *.lock back to uid/gid 10000. Cause (tsk-2026-12-20-993, measured on hermes-profiel-test 2026-12-20): a `hermes`
# run as root in the pod left /opt/data/installs/<id>/.install.lock root-owned; the gateway runs as 10000 and the
# next restart crash-looped on it. stage2-hook.sh does not chown installs/. Never follows symlinks, stays on the
# volume, prints counts only, never fails the pod.
set -u
D=/opt/data
n=0
if [ -d "$D/installs" ] && [ ! -L "$D/installs" ]; then
  c=$(find "$D/installs" -xdev \( ! -uid 10000 -o ! -gid 10000 \) 2>/dev/null | wc -l)
  find "$D/installs" -xdev \( ! -uid 10000 -o ! -gid 10000 \) -exec chown -h 10000:10000 {} + 2>/dev/null
  n=$((n + c))
fi
c=$(find "$D" -xdev -maxdepth 3 -name '*.lock' \( ! -uid 10000 -o ! -gid 10000 \) 2>/dev/null | wc -l)
find "$D" -xdev -maxdepth 3 -name '*.lock' \( ! -uid 10000 -o ! -gid 10000 \) -exec chown -h 10000:10000 {} + 2>/dev/null
n=$((n + c))
echo "fix-owner: files given back to 10000: $n"
exit 0
