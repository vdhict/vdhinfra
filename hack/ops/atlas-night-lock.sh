#!/usr/bin/env bash
# Atlas night lock (wq-213, tsk-2026-11-09-103). brew-upkeep skips its run while
# ~/.local/state/atlas-night.lock exists and is younger than 36 h (pka-wires/brew-upkeep README, step 1).
# Usage: atlas-night-lock.sh set "<reason, e.g. chg-id>" [host]   # host: vdhmini01 (local, default) | vdhllmsrv01
#        atlas-night-lock.sh clear [host]                         # moves the lock aside (no rm, AGR-121)
#        atlas-night-lock.sh status [host]
set -euo pipefail
cmd="${1:?set|clear|status}"; shift
if [ "$cmd" = set ]; then reason="${1:?reason}"; shift; fi
host="${1:-vdhmini01}"
case "$host" in vdhmini01|vdhllmsrv01) ;; *) echo "REFUSED: unknown host $host" >&2; exit 2 ;; esac
L='$HOME/.local/state/atlas-night.lock'
run() { if [ "$host" = vdhmini01 ]; then bash -c "$1"; else ssh -o BatchMode=yes "$host" "$1"; fi; }
ts=$(date -u +%Y%m%dT%H%M%SZ)
case "$cmd" in
  set)    run "mkdir -p \$HOME/.local/state && printf '%s %s\n' '$ts' $(printf '%q' "$reason") > $L && cat $L" ;;
  clear)  run "if [ -e $L ]; then mv $L $L.released-$ts && echo released; else echo absent; fi" ;;
  status) run "if [ -e $L ]; then cat $L; else echo absent; fi" ;;
  *) echo "usage: set|clear|status" >&2; exit 2 ;;
esac
