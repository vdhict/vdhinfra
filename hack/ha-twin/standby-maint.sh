#!/usr/bin/env bash
# Maintenance flag for the HA standby on the Mini (tsk-2026-11-09-951, anti-flapping). While the flag is set the
# standby will not take over, however long main HA is unreachable. It expires by itself (default 30 min, max 180).
#   standby-maint.sh set [minutes] [reason]   standby-maint.sh clear   standby-maint.sh status
# Called by hack/ha/ha-cli.sh (homeassistant.restart and .stop) and by the upgrade runbook. No standby installed: no-op.
set -u
DIR=${STANDBY_DIR:-$HOME/ha-standby}; F=${STANDBY_MAINT_FILE:-$DIR/maintenance}
[ -d "$DIR" ] || exit 0
case "${1:-status}" in
  set)   m=${2:-30}; [[ $m =~ ^[0-9]+$ ]] || m=30; [ "$m" -gt 180 ] && m=180
         umask 077; echo $(( $(date +%s) + m * 60 )) > "$F"; echo "standby maintenance flag set for $m min (${3:-no reason given})" >&2 ;;
  clear) rm -f "$F"; echo "standby maintenance flag cleared" >&2 ;;
  status) if [ -f "$F" ] && [ "$(tr -dc 0-9 < "$F")" -gt "$(date +%s)" ]; then echo "set, $(( ($(tr -dc 0-9 < "$F") - $(date +%s)) / 60 )) min left"; else echo "clear"; fi ;;
  *) echo "usage: $0 set [minutes] [reason] | clear | status" >&2; exit 2 ;;
esac
