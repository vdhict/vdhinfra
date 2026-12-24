#!/bin/sh
# initContainer logclean (tsk-2026-12-23-502, Argus 524-1): remove the Hermes LOG files from the volume before the app
# starts. Older lines in them can hold message text. Runs on the first start with this marker, and again on any start
# more than 7 days after the last clean (Hermes rotates by size only, not by age). Touches only the names below, never
# sessions, memories or a database, never follows a symlinked directory. Prints counts only, never fails the pod;
# without a full success the marker is not written and the next start tries again.
# LOGCLEAN_DATA exists for the offline test only (hack/family-ai/test_logclean.py).
set -u
D=${LOGCLEAN_DATA:-/opt/data}
L=$D/logs
MARK=$D/.family-ai-logclean-502-1

now=$(date +%s)
last=$(cat "$MARK" 2>/dev/null)
case "$last" in ''|0*|*[!0-9]*) last=0 ;; esac
if [ $((now - last)) -lt 604800 ]; then
  echo "logclean: skipped, last clean less than 7 days ago"
  exit 0
fi

n=0
bad=0
drop() {
  if [ ! -L "$1" ] && [ ! -f "$1" ]; then return 0; fi
  if rm -f -- "$1" 2>/dev/null; then n=$((n + 1)); else bad=$((bad + 1)); fi
}

if [ -d "$L" ] && [ ! -L "$L" ]; then
  for f in "$L/agent.log" "$L"/agent.log.[0-9] "$L/gateway.log" "$L"/gateway.log.[0-9] \
           "$L/errors.log" "$L"/errors.log.[0-9] "$L/gateway-stdio.log"; do
    drop "$f"
  done
  # s6-log copies of the gateway's stdout: logs/gateways/<profile>/current and rotations @*.s, @*.u
  if [ -d "$L/gateways" ] && [ ! -L "$L/gateways" ]; then
    for p in "$L"/gateways/*; do
      if [ ! -d "$p" ] || [ -L "$p" ]; then continue; fi
      for f in "$p/current" "$p"/@*.s "$p"/@*.u; do drop "$f"; done
    done
  fi
fi

if [ "$bad" -eq 0 ]; then
  { printf '%s\n' "$now" > "$MARK"; } 2>/dev/null || echo "logclean: marker not written"
fi
echo "logclean: removed $n log files, failed $bad"
exit 0
