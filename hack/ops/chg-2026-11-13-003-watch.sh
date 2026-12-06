#!/usr/bin/env bash
# chg-2026-11-13-003 Argus C10: watch open-webui for 24 h after the gezin_voortgang filter went live.
# Every 120 s: count chat-completion responses by status class and function/filter errors in the open-webui log.
# Status codes and counters only, never message bodies. On any non-2xx chat completion or a filter/function error:
# run the C8 rollback (toggle the function off if active, remove filterIds) via the in-pod script, then stop.
#   hack/ops/chg-2026-11-13-003-watch.sh <in-pod-script> <spec.json> <evidence-dir> [hours=24]
set -uo pipefail
POD_SCRIPT="${1:?in-pod script}"; SPEC="${2:?spec}"; EV="${3:?evidence dir}"; HOURS="${4:-24}"
END=$(( $(date +%s) + HOURS * 3600 ))
LOG="$EV/05-watch-$(date -u +%Y%m%dT%H%MZ).txt"
echo "$(date -u +%FT%TZ) watch start, ${HOURS}h" >> "$LOG"
while [ "$(date +%s)" -lt "$END" ]; do
  L=$(kubectl -n family-ai logs deploy/open-webui -c app --since=130s 2>/dev/null)
  ok=$(printf '%s\n' "$L" | grep -cE '"POST /api/chat/(completions|completed) HTTP/[0-9.]+" 2[0-9][0-9]')
  bad=$(printf '%s\n' "$L" | grep -cE '"POST /api/chat/(completions|completed) HTTP/[0-9.]+" [345][0-9][0-9]')
  ferr=$(printf '%s\n' "$L" | grep -ciE 'gezin_voortgang.*(error|exception|traceback)|(error|exception).*(load|outlet|inlet).*(function|filter)')
  echo "$(date -u +%FT%TZ) chat_2xx=$ok chat_non2xx=$bad filter_err=$ferr" >> "$LOG"
  if [ "$bad" -gt 0 ] || [ "$ferr" -gt 0 ]; then
    echo "$(date -u +%FT%TZ) TRIGGER: rollback (C8)" >> "$LOG"
    kubectl -n family-ai exec -i deploy/open-webui -c app -- python3 -c "$(cat "$POD_SCRIPT")" rollback < "$SPEC" >> "$LOG" 2>&1
    echo "$(date -u +%FT%TZ) rollback done, watch stops" >> "$LOG"
    exit 2
  fi
  sleep 120
done
echo "$(date -u +%FT%TZ) watch end: no trigger in ${HOURS}h" >> "$LOG"
