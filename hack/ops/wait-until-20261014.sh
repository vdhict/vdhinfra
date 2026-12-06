#!/usr/bin/env bash
# Sleep until local HHMM or at most <max_minutes>, whichever first. Prints the reason.
set -uo pipefail
target="${1:?HHMM}"; max="${2:?max_minutes}"
end=$(( $(date +%s) + max*60 ))
while [ "$(date +%s)" -lt "$end" ]; do
  [ "$(date +%H%M)" -ge "$target" ] && { echo "reached $target at $(date +%T)"; exit 0; }
  sleep 15
done
echo "max ${max} min passed at $(date +%T)"; exit 1
