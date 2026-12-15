#!/usr/bin/env bash
# chg-2026-12-15-009 (Larry 2026-12-15 093619): on the Studio (vdhllmsrv01), remove ONLY the uv package cache of the
# Mini kev pilot offload. Runs ON the Studio. One literal path (AGR-121). Dry run by default; --apply deletes.
#
# Target, measured 2026-12-15 before the run (du -sk 1089048 kB, lsof +D empty, no symlink into it from kev-pilot):
#   ~/mini-offload/2026-10-31/kev-pilot/uvcache            ~1.0G  uv wheel/http cache, rebuildable
# KEPT (not in this script): the rest of kev-pilot (kev, kev-4b-*-mlx8 model, hf, py, bin, uv.tgz, scripts, logs)
# and ~/mini-offload/2026-10-31/offsite (11 encrypted vault backups, they stay).
set -euo pipefail

H="/Users/sheijden"
K="$H/mini-offload/2026-10-31/kev-pilot"
TARGET="${K:?}/uvcache"
mode="${1:-dry}"
case "$mode" in dry|--apply) ;; *) echo "REFUSED: unknown mode $mode" >&2; exit 2 ;; esac

# Pre-checks: abort, delete nothing, if one fails.
if [ "$(whoami)" != "sheijden" ] || [ "$(hostname -s)" != "vdhllmsrv01" ]; then echo "STOP: not sheijden@vdhllmsrv01" >&2; exit 3; fi
[ "$TARGET" = "/Users/sheijden/mini-offload/2026-10-31/kev-pilot/uvcache" ] || { echo "REFUSED: unexpected target $TARGET" >&2; exit 2; }
[ -L "$TARGET" ] && { echo "REFUSED: symlink $TARGET" >&2; exit 2; }
for keep in "$K/kev" "$K/hf" "$K/py" "$H/mini-offload/2026-10-31/offsite"; do
  [ -d "$keep" ] || { echo "STOP: kept dir missing $keep" >&2; exit 3; }
done
if find "$K" -path "$TARGET" -prune -o -type l -lname '*uvcache*' -print 2>/dev/null | grep -q .; then
  echo "STOP: a kept tree links into uvcache" >&2; exit 3
fi

freekb() { df -k /System/Volumes/Data | tail -1 | awk '{print $4}'; }
echo "kev-pilot before: $(du -sk "$K" | cut -f1) kB"
before=$(freekb)
if [ ! -e "$TARGET" ]; then
  echo "absent: $TARGET"
else
  o=$(lsof +D "$TARGET" 2>/dev/null | tail -n +2 || true)
  [ -z "$o" ] || { echo "STOP: open files under $TARGET" >&2; echo "$o" | awk '{print $1,$2}' | sort -u >&2; exit 3; }
  sz=$(du -sk "$TARGET" | cut -f1)
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$TARGET"
    { [ -e "$TARGET" ] || [ -L "$TARGET" ]; } && { echo "FAIL: still present $TARGET" >&2; exit 1; }
    echo "removed: $TARGET (${sz} kB)"
  else
    echo "would remove: $TARGET (${sz} kB)"
  fi
fi
after=$(freekb)
echo "kev-pilot after: $(du -sk "$K" | cut -f1) kB"
echo "mode=$mode free_before_kb=$before free_after_kb=$after freed_gb=$(awk -v a="$after" -v b="$before" 'BEGIN{printf "%.1f",(a-b)/1048576}')"
df -k /System/Volumes/Data | tail -1 | awk '{printf "studio free %.1f GiB of %.1f (%.1f%%)\n", $4/1048576, $2/1048576, $4*100/$2}'
