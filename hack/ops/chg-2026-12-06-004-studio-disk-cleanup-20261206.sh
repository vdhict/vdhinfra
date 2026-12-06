#!/usr/bin/env bash
# chg-2026-12-06-004 (tsk-2026-12-06-101): Studio (vdhllmsrv01) disk cleanup, goal >= 150 GB free.
# Runs ON the Studio. Literal paths only (AGR-121). Dry run by default; --apply deletes.
#   usage: chg-2026-12-06-004-studio-disk-cleanup-20261206.sh <trash|mtplx|zimage|venvs|offload> [--apply]
#
# Items (measured 2026-12-06 before the run):
#   trash   ~/.team-trash/2026-12-06 (37G): old Ollama runtimes 0.34.0/0.40.13/0.40.14, an unreferenced
#           34 GB blob moved out of the models dir by Mack today, a retired venv. Current 0.40.21 and
#           flip-back 0.40.19 runtimes live outside the trash and are not touched.
#   mtplx   3 unpinned MTPLX models + the shared-store blobs whose .refs name ONLY those 3 (~49G):
#           Qwen3.8-27B Bare-Speed-FP16, Qwen3.8-27B Optimized-Quality-FP16, Ternary-Bonsai-2-27B.
#           KEPT: Qwen3.6-35B-A3B Optimized-Speed (active pin) and Qwen3.8-27B Optimized-Speed-FP16
#           (target of state/mtplx-previous-pin.json, the flip-back) and every blob either one refs.
#   zimage  HF cache Tongyi-MAI/Z-Image-Turbo (31G). pka-imagegen defaults to flux2-klein-4b and its
#           SPEC (2026-09-11 section 11 Q2) marks the Z-Image 31 GB as reclaimable. FLUX.2-klein kept.
#   venvs   ~/backups/retired-venvs-20261105 (2.5G).
#   offload ~/mini-offload/2026-11-02 (effort-sweep runs the README calls discarded team data + 3 golive
#           canary test repos) and ~/mini-offload/2026-11-06 (mack-ci-green: Go build cache + grype DB).
#           Added after the owner's go via Larry 2026-12-06 10:18; no user found (no lsof, plist, cron, script).
# Not touched: ~/mini-offload/2026-10-31 (offsite/ = 11 encrypted mypka backups 10-16..10-28 that exist
# nowhere else on the Studio, mypka-offsite keeps 14 days; kev-pilot/ = a clone with local-only commits and
# ignored eval data), Ollama models (qwen3:30b-a3b is the default model of doc-extract-local), qwen4.
set -euo pipefail

TRASH="/Users/sheijden/.team-trash/2026-12-06"
HUB="/Users/sheijden/household-ai/runtime/mtplx-models/hub"
HF="/Users/sheijden/.cache/huggingface/hub"
VENVS="/Users/sheijden/backups/retired-venvs-20261105"
OFFLOAD="/Users/sheijden/mini-offload"
OLLAMA_MANIFESTS="/Users/sheijden/.ollama/models/manifests"
ACTIVE_PIN="/Users/sheijden/household-ai/state/mtplx-active-pin.json"
PREV_PIN="/Users/sheijden/household-ai/state/mtplx-previous-pin.json"

MTPLX_BLOBS=(
  05/05f0255f229e752875770361c4532dcf87a563da190dbed715f8e5ce4f8cd9bd
  06/0698070888d5fe327fc255bec9ad03fe197e97c0195310b2c42eb30fd50f8013
  09/098869476057a82298b6fdc1b487c36b7f9a097036e64045e0f4c2517cd3f1bb
  16/1613c59deb4c543d62f4fdb29b1c01aac8552359275389401345d15aa0a43300
  83/8341912b7a8d05260311c13f1cabb7f2b62757cefaf4c691ed496d0d12cc9da7
  ad/ad2f1865f13c0a578646691a97c470c93c98b80db36f743ae77a110a47e9f109
  ad/adce3ba041f5297ef65aa7f409ddcaa661f12cf42145843ef2cd6882d00c97a9
  c1/c1ad0355e5e1f200a4f9d2ddc4f3a0ca54c01534067aa2aadc50b176913ddb01
  c6/c61ab85ced3bca21673b619e5c1716f0a2097d7d8c61ca7f246965c308c83d69
  d6/d64f22c7a33841e4420978bde2502c27b37106587dbd834a93cc06ceac7fc8b4
  dd/ddca7e708ff0da8902fdcef5209d5eea8bf922715733eb02f93026a37478e426
  e2/e265db222d199cd5960aec1c2523b59ad95193428e277c0a0874b710b765508b
)
MTPLX_DIRS=(
  models--Youssofal--Qwen3.8-27B-MTPLX-Bare-Speed-FP16
  models--Youssofal--Qwen3.8-27B-MTPLX-Optimized-Quality-FP16
  models--Youssofal--Ternary-Bonsai-2-27B-MTPLX-Optimized-Speed
)

item="${1:?usage: $0 <trash|mtplx|zimage|venvs|offload> [--apply]}"
mode="${2:-dry}"
TARGETS=()
case "$item" in
  trash)  TARGETS=("${TRASH:?}") ;;
  zimage) TARGETS=("${HF:?}/models--Tongyi-MAI--Z-Image-Turbo") ;;
  venvs)  TARGETS=("${VENVS:?}") ;;
  offload) TARGETS=("${OFFLOAD:?}/2026-11-02" "${OFFLOAD:?}/2026-11-06") ;;
  mtplx)
    for d in "${MTPLX_DIRS[@]}"; do TARGETS+=("${HUB:?}/$d"); done
    for b in "${MTPLX_BLOBS[@]}"; do
      TARGETS+=("${HUB:?}/blobs/$b" "${HUB:?}/blobs/$b.lock" "${HUB:?}/blobs/$b.refs")
    done ;;
  *) echo "REFUSED: unknown item $item" >&2; exit 2 ;;
esac

# Exact allow-list: anything else is refused.
allowed() {
  case "$1" in
    "$TRASH"|"$VENVS"|"$HF"/models--Tongyi-MAI--Z-Image-Turbo) return 0 ;;
    "$OFFLOAD"/2026-11-02|"$OFFLOAD"/2026-11-06) return 0 ;;
    "$HUB"/models--Youssofal--Qwen3.8-27B-MTPLX-Bare-Speed-FP16) return 0 ;;
    "$HUB"/models--Youssofal--Qwen3.8-27B-MTPLX-Optimized-Quality-FP16) return 0 ;;
    "$HUB"/models--Youssofal--Ternary-Bonsai-2-27B-MTPLX-Optimized-Speed) return 0 ;;
    "$HUB"/blobs/[0-9a-f][0-9a-f]/[0-9a-f]*[0-9a-f]|"$HUB"/blobs/[0-9a-f][0-9a-f]/[0-9a-f]*.lock|"$HUB"/blobs/[0-9a-f][0-9a-f]/[0-9a-f]*.refs) return 0 ;;
    *) return 1 ;;
  esac
}

# Pre-checks (abort the item, delete nothing, if any fails).
precheck() {
  case "$item" in
    trash)
      for h in daea797ee6a0390bb39e5326cc8655400d2adaff038a9ef663991723546af1f5 \
               fa3362663e3f003bf4b5af85b263beab3f9ca2deb1375b4237445cba3e159b2e; do
        if grep -rqs "$h" "$OLLAMA_MANIFESTS"; then echo "STOP: Ollama manifest references $h" >&2; exit 3; fi
      done
      for v in v0.40.19 v0.40.21; do
        [ -x "/Users/sheijden/household-ai/runtime/ollama/$v/ollama" ] || { echo "STOP: household runtime $v missing" >&2; exit 3; }
        [ -x "/Users/sheijden/local-bench/runtime/$v/ollama" ] || { echo "STOP: local-bench runtime $v missing" >&2; exit 3; }
        [ -e "$TRASH/$v" ] && { echo "STOP: runtime $v is inside the trash" >&2; exit 3; }
      done ;;
    mtplx)
      grep -q '"repo": "Youssofal/Qwen3.6-35B-A3B-MTPLX-Optimized-Speed"' "$ACTIVE_PIN" || { echo "STOP: active pin changed" >&2; exit 3; }
      grep -q 'Qwen3.8-27B-MTPLX-Optimized-Speed-FP16' "$PREV_PIN" || { echo "STOP: previous pin changed" >&2; exit 3; }
      for b in "${MTPLX_BLOBS[@]}"; do
        if grep -qE 'Qwen3.6-35B-A3B-MTPLX-Optimized-Speed|Qwen3.8-27B-MTPLX-Optimized-Speed-FP16' "$HUB/blobs/$b.refs"; then
          echo "STOP: blob $b is referenced by a kept model" >&2; exit 3
        fi
      done ;;
  esac
  for t in "${TARGETS[@]}"; do
    [ -e "$t" ] || continue
    if [ -d "$t" ]; then o=$(lsof +D "$t" 2>/dev/null | tail -n +2 || true); else o=$(lsof "$t" 2>/dev/null | tail -n +2 || true); fi
    [ -z "$o" ] || { echo "STOP: open files under $t" >&2; echo "$o" | awk '{print $1,$2}' | sort -u >&2; exit 3; }
  done
}

freekb() { df -k /System/Volumes/Data | tail -1 | awk '{print $4}'; }
precheck
before=$(freekb)
total=0
for t in "${TARGETS[@]}"; do
  allowed "$t" || { echo "REFUSED: unexpected target $t" >&2; exit 2; }
  if [ ! -e "$t" ] && [ ! -L "$t" ]; then echo "absent: $t"; continue; fi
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
echo "item=$item mode=$mode targets_kb=$total free_before_kb=$before free_after_kb=$after freed_gb=$(awk -v a="$after" -v b="$before" 'BEGIN{printf "%.1f",(a-b)/1048576}')"
df -k /System/Volumes/Data | tail -1 | awk '{printf "studio free %.1f GB (%.1f%%)\n", $4/1048576, $4*100/$2}'
