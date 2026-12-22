#!/usr/bin/env bash
# "flux" for the proof. Rendering is the real CLI. Suspend and resume are only written down: the right to patch a
# Flux Kustomization is cluster-admin in practice, so this Job does not have it. NOT PROVEN here: flux suspend/resume.
set -euo pipefail
case "$*" in
  "build kustomization dr-proef-app "*" --dry-run") exec "$TOOLS/flux" "$@" ;;
  "suspend ks dr-proef-app" | "resume ks dr-proef-app") echo "$1" >> "$WORK/flux-calls" ;;
  *) echo "flux-gate: refused: $*" >&2; exit 64 ;;
esac
