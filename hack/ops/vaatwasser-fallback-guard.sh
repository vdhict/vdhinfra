#!/usr/bin/env bash
# vaatwasser-fallback-guard.sh: after a planned night run, stop a fallback into an OLD delayed start.
# Team rule (AGR-120, Larry 2026-10-16): when the dishwasher drops back into delayedstart within
# WATCH_S of "finished" and the door has not been opened since "finished", press stop (nothing runs
# yet: a delayed start only). Model-free; writes one line per event to LOG. No notifications.
#   nohup hack/ops/vaatwasser-fallback-guard.sh <deadline-HHMM> >/dev/null 2>&1 &
set -u
H="${HA_CLI:-$HOME/Code/homelab-migration/ha-cli.sh}"
DEADLINE="${1:?deadline HHMM (stop waiting for finished)}"
WATCH_S="${WATCH_S:-600}"
LOG="${LOG:-$HOME/Library/Logs/vaatwasser-fallback-guard.log}"
st() { "$H" state "$1" 2>/dev/null | awk '{print $3}'; }
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

log "start: waiting for the end of the run until $DEADLINE"
# "finished" can last only ~5 s before "ready" (measured 2026-10-17), so detect the END of the run:
# seen "run" once, then any other state. Poll fast enough to catch a fallback that follows within ~40 s.
seen_run=0
while :; do
  s="$(st sensor.vaatwasser_status)"
  [ "$s" = "run" ] && seen_run=1
  [ "$seen_run" = 1 ] && [ "$s" != "run" ] && [ -n "$s" ] && break
  [ "$(date +%H%M)" -ge "$DEADLINE" ] && [ "$(date +%H%M)" -lt 2000 ] && { log "deadline reached, no end of run seen; exit"; exit 1; }
  sleep 10
done
log "end of run seen (status $s); watching ${WATCH_S}s for a fallback, door must stay closed"
end=$(( $(date +%s) + WATCH_S ))
opened=0
while [ "$(date +%s)" -lt "$end" ]; do
  [ "$(st sensor.vaatwasser_deur)" = "open" ] && opened=1
  if [ "$(st sensor.vaatwasser_status)" = "delayedstart" ]; then
    if [ "$opened" = 0 ]; then
      "$H" call button.press '{"entity_id":"button.vaatwasser_stop_programma"}' >/dev/null 2>&1
      sleep 20
      log "fallback delayedstart detected, door not opened since finished: stop pressed; status now $(st sensor.vaatwasser_status)"
    else
      log "fallback delayedstart detected but the door was opened since finished: left alone"
    fi
    exit 0
  fi
  sleep 10
done
log "no fallback within ${WATCH_S}s; status $(st sensor.vaatwasser_status)"
