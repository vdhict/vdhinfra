#!/usr/bin/env bash
# chg-2026-12-15-003 (tsk-2026-10-23-008, wq-413): free disk on the Mini (vdhmini01) before macOS 27.
#   Library/Caches/grype, Library/Caches/trivy   scanner DBs, regenerate on next scan. Checked 15-12: every
#       script that pins a grype DB (passkey-point advisory-check.ts / compliance/grype.ts) sets its own
#       GRYPE_DB_CACHE_DIR; nothing in hack/, ~/Code/pka-wires or launchd plists points at these paths.
#   .team-work/kpc122-96738/grypedb               team temp grype DB (14-12), no process holds it, no reference.
#   mise installs                                 old versions with a newer one of the same tool installed and
#       no exact or prefix pin in ~/Code, ~/Code/pka-wires, ~/.config/mise or launchd plists (grep 15-12).
#   podman machine podman-machine-default         team VM, stopped 14-12 15:37, 0 images/containers (Larry 14-12);
#       removed only if `podman machine list` does not report it running.
# Not touched: ms-playwright (kiosk-verify), ~/.lmstudio, LM Studio / Claude.app / Ollama.
# Literal paths only (AGR-121). Dry run by default; --apply deletes.
set -euo pipefail
H="/Users/sheijden"
M="${H:?}/.local/share/mise/installs"
TARGETS=(
  "${H:?}/Library/Caches/grype"
  "${H:?}/Library/Caches/trivy"
  "${H:?}/.team-work/kpc122-96738/grypedb"
  "${M:?}/aqua-cli-cli/2.95.0"
  "${M:?}/aqua-cli-cli/2.101.0"
  "${M:?}/aqua-cloudflare-cloudflared/2026.9.1"
  "${M:?}/aqua-cloudflare-cloudflared/2026.9.3"
  "${M:?}/aqua-fluxcd-flux2/2.9.5"
  "${M:?}/aqua-helmfile-helmfile/1.6.0"
  "${M:?}/aqua-helmfile-helmfile/1.8.0"
  "${M:?}/aqua-mikefarah-yq/4.53.3"
  "${M:?}/aqua-mikefarah-yq/4.53.6"
  "${M:?}/aqua-siderolabs-talos/1.14.1"
  "${M:?}/aqua-siderolabs-talos/1.14.3"
)
PODMAN="${H:?}/.local/opt/podman-6.1.3/bin/podman"
PMDIR="${H:?}/.local/share/containers/podman/machine"
mode="${1:-dry}"
case "$mode" in dry|--apply) ;; *) echo "usage: $0 [--apply]" >&2; exit 2 ;; esac

for t in "${TARGETS[@]}"; do
  case "$t" in
    "$H"/Library/Caches/grype|"$H"/Library/Caches/trivy|"$H"/.team-work/kpc122-96738/grypedb) ;;
    "$M"/aqua-cli-cli/2.95.0|"$M"/aqua-cli-cli/2.101.0) ;;
    "$M"/aqua-cloudflare-cloudflared/2026.9.1|"$M"/aqua-cloudflare-cloudflared/2026.9.3) ;;
    "$M"/aqua-fluxcd-flux2/2.9.5|"$M"/aqua-helmfile-helmfile/1.6.0|"$M"/aqua-helmfile-helmfile/1.8.0) ;;
    "$M"/aqua-mikefarah-yq/4.53.3|"$M"/aqua-mikefarah-yq/4.53.6) ;;
    "$M"/aqua-siderolabs-talos/1.14.1|"$M"/aqua-siderolabs-talos/1.14.3) ;;
    *) echo "REFUSED: unexpected target $t" >&2; exit 2 ;;
  esac
  [ -L "$t" ] && { echo "REFUSED: symlink $t" >&2; exit 2; }
  [ -e "$t" ] || { echo "absent: ${t#$H/}"; continue; }
  sz=$(du -sk "$t" | cut -f1)
  if [ "$mode" = "--apply" ]; then
    rm -rf -- "$t"; [ -e "$t" ] && { echo "FAIL: still present $t" >&2; exit 1; }; echo "removed: ${t#$H/} (${sz} kB)"
  else echo "would remove: ${t#$H/} (${sz} kB)"; fi
done

# podman machine: only when present and not running.
if [ -x "$PODMAN" ] && [ -d "$PMDIR" ]; then
  list=$("$PODMAN" machine list --format '{{.Name}} {{.Running}}' 2>&1) || { echo "REFUSED: podman machine list failed: $list" >&2; exit 2; }
  case "$list" in
    "podman-machine-default* false"|"podman-machine-default false") ;;
    "") echo "podman: no machine listed" ;;
    *) echo "REFUSED: podman machine state not 'stopped default only': $list" >&2; exit 2 ;;
  esac
  if [ -n "$list" ]; then
    sz=$(du -sk "$PMDIR" | cut -f1)
    if [ "$mode" = "--apply" ]; then
      "$PODMAN" machine rm -f podman-machine-default
      [ -e "$PMDIR/applehv/podman-machine-default-arm64.raw" ] && { echo "FAIL: VM disk still present" >&2; exit 1; }
      echo "removed: podman machine podman-machine-default (machine dir was ${sz} kB)"
    else echo "would remove: podman machine podman-machine-default (machine dir ${sz} kB)"; fi
  fi
else echo "podman: no binary or machine dir"; fi
df -h /
