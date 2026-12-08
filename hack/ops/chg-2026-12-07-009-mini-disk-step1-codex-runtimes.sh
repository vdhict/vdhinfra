#!/usr/bin/env bash
# chg-2026-12-07-009 step 1: Mini disk before macOS 27 (tsk-2026-10-23-008).
# Removes ~/.cache/codex-runtimes (~1.5 GiB), a regenerable codex runtime cache (AGR-130 own temp data).
# Guard: refuses while ANY codex process runs (pgrep -f '[c]odex'). Literal path only (AGR-121).
# Dry run by default; --apply deletes.
set -euo pipefail
T="/Users/sheijden/.cache/codex-runtimes"
mode="${1:-dry}"
case "$T" in /Users/sheijden/.cache/codex-runtimes) ;; *) echo "REFUSED: unexpected target" >&2; exit 2 ;; esac
[ -L "$T" ] && { echo "REFUSED: symlink $T" >&2; exit 2; }
df -k /System/Volumes/Data | tail -1 | awk '{printf "before: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
if [ ! -e "$T" ]; then echo "absent: $T"; exit 0; fi
n=$(pgrep -f '[c]odex' | wc -l | tr -d ' ')
if [ "$n" != "0" ]; then echo "BLOCKED: $n codex process(es) running; not removing" >&2; exit 3; fi
sz=$(du -sk "$T" | cut -f1)
if [ "$mode" = "--apply" ]; then
  rm -rf -- "${T:?}"; [ -e "$T" ] && { echo "FAIL: still present $T" >&2; exit 1; }; echo "removed: $T (${sz} kB)"
else echo "would remove: $T (${sz} kB)"; fi
df -k /System/Volumes/Data | tail -1 | awk '{printf "after: mini free %.2f GiB (%.2f%%)\n", $4/1048576, $4*100/$2}'
