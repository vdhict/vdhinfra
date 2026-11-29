#!/bin/sh
# chg-2026-11-25-008 (wq-132): free disk on vdhmini01 by deleting Atlas's own finished test-VM scratch dir.
# Target: the wq-017 golden-VM test copy (boot.qcow2, vars.fd, serial.log, fx/, gen/), 4.4 GiB.
# wq-017 closed 2026-11-20 (chg-2026-11-20-080). Own temp data (AGR-130); delete via script per AGR-121.
# Literal path only; refuses anything else.
set -eu
T="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad/wq017-tc"
case "$T" in
  */scratchpad/wq017-tc) ;;
  *) echo "refuse: unexpected target" >&2; exit 2 ;;
esac
[ -d "$T" ] || { echo "nothing to do: $T absent"; exit 0; }
[ -f "$T/boot.qcow2" ] || { echo "refuse: $T does not look like the wq-017 test VM" >&2; exit 2; }
echo "before: $(du -sh "$T" | cut -f1)"
rm -rf -- "$T"
[ ! -e "$T" ] && echo "deleted: $T"
df -h / | tail -1
