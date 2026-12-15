#!/usr/bin/env bash
# chg-2026-12-15-002 (Larry 2026-12-14 225306, 2026-12-15 052820 + 071357): Studio (vdhllmsrv01) disk below the
# 15% threshold of the household Ollama update (5.1% free, 23.5 GiB of 460, measured 2026-12-15 07:2x).
# Runs ON the Studio. Literal paths only (AGR-121). Dry run by default; --apply deletes.
#
# Targets: team temp data only (AGR-130), measured 2026-12-15 before the run:
#   ~/.team-trash/2026-12-14/models4bit                     30G  MLX 4-bit download of the oMLX trial (14-12)
#   ~/.team-trash/2026-12-14/base3-*-cache (6 dirs)        ~21G  oMLX SSD KV caches of Mack's 14-12 runs 22:27-22:50
#   ~/.team-trash/2026-12-12                               6.5G  mtplx-session-bank, moved to trash 12-12 04:47
#   ~/local-bench/omlx-trial/models                         33G  Qwen4-35B-A3B-oQ4e-mtp; oMLX trial done, not adopted
# KEPT (not in this script): ~/local-bench/mtplx3-trial/models (36G, possible household move to MTPLX 3),
# ~/.cache/huggingface, ~/Library/Caches/ollama, ~/mini-offload, ~/team-archive, the rest of omlx-trial (logs, venv).
set -euo pipefail

H="/Users/sheijden"
T14="$H/.team-trash/2026-12-14"
TARGETS=(
  "${T14:?}/models4bit"
  "${T14:?}/base3-mlx4bit-cache"
  "${T14:?}/base3-mlx4bit-mtpoff-cache"
  "${T14:?}/base3-oq4e-cache"
  "${T14:?}/base3-oq4e-mtpoff-cache"
  "${T14:?}/base3-oq4e-mtpon-cache"
  "${T14:?}/base3-oq4e-mtpon-nooff-cache"
  "${H:?}/.team-trash/2026-12-12"
  "${H:?}/local-bench/omlx-trial/models"
)
mode="${1:-dry}"
case "$mode" in dry|--apply) ;; *) echo "REFUSED: unknown mode $mode" >&2; exit 2 ;; esac

allowed() {
  case "$1" in
    "$T14"/models4bit|"$T14"/base3-mlx4bit-cache|"$T14"/base3-mlx4bit-mtpoff-cache) return 0 ;;
    "$T14"/base3-oq4e-cache|"$T14"/base3-oq4e-mtpoff-cache|"$T14"/base3-oq4e-mtpon-cache) return 0 ;;
    "$T14"/base3-oq4e-mtpon-nooff-cache) return 0 ;;
    "$H"/.team-trash/2026-12-12|"$H"/local-bench/omlx-trial/models) return 0 ;;
    *) return 1 ;;
  esac
}

# Pre-checks: abort everything, delete nothing, if one fails.
if [ "$(whoami)" != "sheijden" ] || [ "$(hostname -s)" != "vdhllmsrv01" ]; then echo "STOP: not sheijden@vdhllmsrv01" >&2; exit 3; fi
if pgrep -f omlx >/dev/null; then echo "STOP: an omlx process is running" >&2; exit 3; fi
[ -d "$H/local-bench/mtplx3-trial/models" ] || { echo "STOP: kept mtplx3-trial/models missing" >&2; exit 3; }
if find "$H/local-bench/mtplx3-trial" "$H/household-ai" -type l -lname '*omlx-trial*' 2>/dev/null | grep -q .; then
  echo "STOP: a kept tree links into omlx-trial" >&2; exit 3
fi
for t in "${TARGETS[@]}"; do
  allowed "$t" || { echo "REFUSED: unexpected target $t" >&2; exit 2; }
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || continue
  o=$(lsof +D "$t" 2>/dev/null | tail -n +2 || true)
  [ -z "$o" ] || { echo "STOP: open files under $t" >&2; echo "$o" | awk '{print $1,$2}' | sort -u >&2; exit 3; }
done

freekb() { df -k /System/Volumes/Data | tail -1 | awk '{print $4}'; }
before=$(freekb)
total=0
for t in "${TARGETS[@]}"; do
  if [ ! -e "$t" ]; then echo "absent: $t"; continue; fi
  sz=$(du -sk "$t" | cut -f1); total=$((total + sz))
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$t"
    { [ -e "$t" ] || [ -L "$t" ]; } && { echo "FAIL: still present $t" >&2; exit 1; }
    echo "removed: $t (${sz} kB)"
  else
    echo "would remove: $t (${sz} kB)"
  fi
done
after=$(freekb)
echo "mode=$mode targets_kb=$total free_before_kb=$before free_after_kb=$after freed_gb=$(awk -v a="$after" -v b="$before" 'BEGIN{printf "%.1f",(a-b)/1048576}')"
df -k /System/Volumes/Data | tail -1 | awk '{printf "studio free %.1f GiB of %.1f (%.1f%%)\n", $4/1048576, $2/1048576, $4*100/$2}'
