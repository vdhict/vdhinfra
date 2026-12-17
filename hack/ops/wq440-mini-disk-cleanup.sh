#!/usr/bin/env bash
# wq-440 (chg-2026-12-17-014): free disk on the Mini (vdhmini01) before the macOS 27 update. Caches only.
# Literal paths only (AGR-121). Dry run by default; `--apply` removes group A; `--apply --with-ask` also group B.
#   A  npx cache, podman machine image download caches (re-downloaded on `machine init`), old playwright browsers, electron + node-gyp caches
#   B  owner decides: codex-runtimes cache, passkey-point-compliance tools, scratchpad dl (r11 kept: Argus working sets)
set -euo pipefail
H="${HOME:?}"
S="/private/tmp/claude-501/-Users-sheijden-Code-homelab-migration-vdhinfra/ee591319-eebc-404d-a6ee-14e79ef61e04/scratchpad"
A=(
"${H}/.npm/_npx"
"${H}/.local/share/containers/podman/machine/libkrun/cache/e4b416b1758cb94b477d0c27e265b9180e8d52ee529df9276d726206ea69b883.raw.zst"
"${H}/.local/share/containers/podman/machine/applehv/cache/e4b416b1758cb94b477d0c27e265b9180e8d52ee529df9276d726206ea69b883.raw.zst"
"${H}/Library/Caches/ms-playwright/chromium-1217"
"${H}/Library/Caches/ms-playwright/chromium_headless_shell-1217"
"${H}/Library/Caches/ms-playwright/ffmpeg-1011"
"${H}/Library/Caches/electron"
"${H}/Library/Caches/node-gyp"
)
B=(
"${H}/.cache/codex-runtimes"
"${H}/.cache/passkey-point-compliance/tools"
"${S:?}/dl"
)
mode="${1:-dry}"; T=("${A[@]}"); [ "${2:-}" = "--with-ask" ] && T+=("${B[@]}")
tot=0
for t in "${T[@]}"; do
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || { echo "absent: $t"; continue; }
  sz=$(du -sk "$t" | cut -f1); tot=$((tot+sz))
  if [ "$mode" = "--apply" ]; then rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: $t (${sz} kB)"
  else echo "would remove: $t (${sz} kB)"; fi
done
echo "total: $((tot/1024)) MiB"
