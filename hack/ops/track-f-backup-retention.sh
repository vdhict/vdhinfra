#!/usr/bin/env bash
# track-f-backup-retention.sh: retire old track-F key material on the Mini (Argus C4, tsk-2026-12-06-301).
# The etcd snapshots and the talhelper render dirs hold every cluster Secret plus the CA and secretbox keys.
# This keeps the N newest of each track-F class and deletes the rest. This file is the AGR-121 route for a
# delete: a reviewed script, called on its own, explicit paths, "${var:?}" guards.
#
# Usage:  track-f-backup-retention.sh [--keep N]            # dry run (default): lists what would go, deletes nothing
#         track-f-backup-retention.sh [--keep N] --apply    # deletes (Atlas runs this, not the wrapper)
# Default N=2. Refuses while ops lock cluster-track-f is held (a step is running or halted).
#
# Scope (only these names, only in the one directory below, never recursive outside a matched render dir):
#   etcd-track-f-*.db                 etcd snapshots written by track-f-step.sh
#   render-*/                         talhelper renders (6 machine configs + talosconfig) written by track-f-step.sh
#   upgrade-k8s-*.txt|.log            upgrade-k8s dry-run / run / rollback output
#   talos-upgrade-*.log               talosctl upgrade output
# Out of scope, never touched: everything else in the directory (e.g. the 2026-10-05 node03 files, age.key).
set -euo pipefail

BASE="/Users/sheijden/Code/homelab-migration/config/talos-backups"   # literal, no env override
LOCKREPO="/Users/sheijden/Code/homelab-migration/vdhinfra"
KEEP=2; APPLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --keep) KEEP="${2:?}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    *) sed -n '2,19p' "$0"; exit 2 ;;
  esac
done
case "$KEEP" in ''|*[!0-9]*) echo "--keep must be a number" >&2; exit 2 ;; esac
[ "$KEEP" -ge 1 ] || { echo "--keep must be >= 1" >&2; exit 2; }
[ -d "$BASE" ] || { echo "missing $BASE" >&2; exit 2; }
if "$LOCKREPO/ops/ops" lock list 2>/dev/null | grep -q '^cluster-track-f '; then
  echo "refused: ops lock cluster-track-f is held (a step is running or halted)" >&2; exit 3
fi

# list entries of one class, newest first (mtime), names only
newest_first() {  # $1 = find -name pattern, $2 = f|d
  find "$BASE" -mindepth 1 -maxdepth 1 -type "$2" -name "$1" -print0 \
    | xargs -0 stat -f '%m %N' 2>/dev/null | sort -rn | awk '{ $1=""; sub(/^ /,""); print }' \
    | while IFS= read -r p; do basename "$p"; done
}

retire() {  # $1 = name inside BASE, $2 = f|d
  local name="${1:?}"
  case "$name" in */*|.*|'') echo "refused odd name: $name" >&2; return 1 ;; esac
  local p="${BASE:?}/${name:?}"
  if [ "$APPLY" = 1 ]; then
    if [ "$2" = d ]; then rm -rf -- "${p:?}"; else rm -f -- "${p:?}"; fi
    echo "deleted  $name"
  else
    echo "would delete  $name"
  fi
}

total=0
for cls in "etcd-track-f-*.db f" "render-* d" "upgrade-k8s-*.txt f" "upgrade-k8s-*.log f" "talos-upgrade-*.log f"; do
  pat="${cls% *}"; typ="${cls##* }"; i=0
  while IFS= read -r n; do
    [ -n "$n" ] || continue
    i=$((i + 1))
    if [ "$i" -le "$KEEP" ]; then echo "keep          $n"; else retire "$n" "$typ"; total=$((total + 1)); fi
  done < <(newest_first "$pat" "$typ")
done
echo "$([ "$APPLY" = 1 ] && echo deleted || echo "would delete"): $total entries (keep $KEEP per class) in $BASE"
