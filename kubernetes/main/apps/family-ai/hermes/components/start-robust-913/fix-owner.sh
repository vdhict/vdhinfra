#!/bin/sh
# initContainer fix-owner (root, only CHOWN/DAC_OVERRIDE/FOWNER): give files under /opt/data/installs and every
# *.lock back to uid/gid 10000. Cause (tsk-2026-12-20-993, measured on hermes-profiel-test 2026-12-20): a `hermes`
# run as root in the pod left /opt/data/installs/<id>/.install.lock root-owned; the gateway runs as 10000 and the
# next restart crash-looped on it. stage2-hook.sh does not chown installs/. Never follows symlinks, stays on the
# volume, prints counts only, never fails the pod.
# tsk-2026-12-22-913: the same for plugins/, .plugins.old and .plugins.new. A plugin imported as root in the pod
# (kubectl exec) left a root-owned __pycache__ there; seed-once (uid 10000) could not rm -rf the old plugin dir and
# the pod crash-looped. Work rule: never load a plugin as root in a pod; use uid 10000 and `python3 -B` with
# PYTHONDONTWRITEBYTECODE=1 (the app container sets that env as well).
# FIX_OWNER_DATA / FIX_OWNER_UID / FIX_OWNER_GID exist for the offline test only (hack/family-ai/test_fix_owner.py).
set -u
D=${FIX_OWNER_DATA:-/opt/data}
U=${FIX_OWNER_UID:-10000}
G=${FIX_OWNER_GID:-10000}
n=0
for sub in installs plugins .plugins.old .plugins.new; do
  if [ -d "$D/$sub" ] && [ ! -L "$D/$sub" ]; then
    c=$(find "$D/$sub" -xdev \( ! -uid "$U" -o ! -gid "$G" \) 2>/dev/null | wc -l)
    find "$D/$sub" -xdev \( ! -uid "$U" -o ! -gid "$G" \) -exec chown -h "$U:$G" {} + 2>/dev/null
    n=$((n + c))
  fi
done
c=$(find "$D" -xdev -maxdepth 3 -name '*.lock' \( ! -uid "$U" -o ! -gid "$G" \) 2>/dev/null | wc -l)
find "$D" -xdev -maxdepth 3 -name '*.lock' \( ! -uid "$U" -o ! -gid "$G" \) -exec chown -h "$U:$G" {} + 2>/dev/null
n=$((n + c))
echo "fix-owner: files given back to $U: $n"
exit 0
