#!/usr/bin/env bash
# wq-447 / inc-2026-12-17-003: remove the two podman machines created on 2026-12-17 for the Talos test cluster
# (talostest ~7 GB, podman-machine-default ~3 GB, never used). Recreated on demand for the Monday retry (wq-448).
# Literal names only (AGR-121). Dry run by default; --apply removes. Refuses a running machine.
set -euo pipefail
P="${HOME:?}/.local/opt/podman-6.1.3/bin/podman"
mode="${1:-dry}"
for m in talostest podman-machine-default k2squidhv k2squid; do
  case "$m" in talostest|podman-machine-default|k2squidhv|k2squid) ;; *) echo "REFUSED: $m" >&2; exit 2 ;; esac
  line=$("$P" machine list --format '{{.Name}} {{.Running}}' 2>/dev/null | awk -v n="$m" '$1==n || $1==n"*"')
  [ -z "$line" ] && { echo "absent: $m"; continue; }
  case "$line" in *true*) echo "REFUSED: $m is running" >&2; exit 2 ;; esac
  if [ "$mode" = "--apply" ]; then "$P" machine rm -f "$m" >/dev/null && echo "removed: $m"; else echo "would remove: $m"; fi
done
