#!/bin/sh
# postStart hook of the app container (tsk-2026-12-20-993): after a restart in the middle of a turn the gateway
# fences that turn 'unknown' and every later turn of that session, the same first question included, gets
# 400 unknown_execution until `hermes sessions discard`. Wait for the gateway, then acknowledge every unknown
# admission as uid 10000. The lost question is not replayed (the gateway's own rule). Counts only in the log,
# never fails the container (a failing hook would kill it).
PY=/opt/hermes/.venv/bin/python
[ -x "$PY" ] || PY=python3
log() { echo "discard-unknown: $*" > /proc/1/fd/1 2>/dev/null || echo "discard-unknown: $*"; }
i=0
until "$PY" -c 'import socket;socket.create_connection(("127.0.0.1",8642),1)' 2>/dev/null; do
  i=$((i + 1))
  [ "$i" -gt 150 ] && { log "gateway not up after 150 s, nothing done"; exit 0; }
  sleep 1
done
sleep 5
ids=$("$PY" -c '
import sqlite3
try:
    c = sqlite3.connect("file:/opt/data/state.db?mode=ro", uri=True, timeout=5)
    for (s,) in c.execute("select distinct target_session_id from session_admissions where status=?", ("unknown",)):
        print(s)
except Exception:
    pass
' 2>/dev/null)
n=0; f=0
for id in $ids; do
  case "$id" in *[!A-Za-z0-9_.-]*|"") continue ;; esac
  if setpriv --reuid=10000 --regid=10000 --clear-groups env HOME=/opt/data HERMES_HOME=/opt/data \
       hermes sessions discard --yes "$id" >/dev/null 2>&1; then n=$((n + 1)); else f=$((f + 1)); fi
done
log "unknown turns acknowledged: $n, failed: $f"
exit 0
