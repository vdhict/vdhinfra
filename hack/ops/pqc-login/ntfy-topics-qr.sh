#!/bin/bash
# ntfy-topics-qr.sh (PQC rank 9): SANDER runs this on his laptop. Shows one QR code per NEW ntfy.sh alert topic
# (ntfy://ntfy.sh/<topic>), straight from the Mini file; scan with the phone camera and open in the ntfy app to subscribe.
# Needs `qrencode` locally (brew install qrencode / pacman -S qrencode). Topic names are not printed unless --text.
set -euo pipefail
MINI="${MINI:-vdhmini01}"
command -v qrencode >/dev/null || { echo "qrencode ontbreekt (brew install qrencode)"; exit 1; }
i=0; ssh "$MINI" 'cat ~/pqc-a/login-state/ntfy-topics.new' | while read -r t; do
  i=$((i+1)); echo; echo "=== onderwerp $i ($( [ $i = 1 ] && echo alarmen || echo hartslag ))"
  printf 'ntfy://ntfy.sh/%s' "$t" | qrencode -t ansiutf8
  [ "${1:-}" = "--text" ] && echo "$t"
done
