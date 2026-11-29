#!/bin/sh
# pka:summary=Every 5 min: log and team-alert (low priority, no sound) when the household Ollama :11434 holds a 30B+ model
# tsk-2026-11-22-121, Larry 093452: all 35B work runs on local-bench :11435; :11434 keeps only smaller models.
# Read-only against Ollama (/api/ps). Alert via pka-alert --info (TEAM channel, ntfy priority 2, throttled by pka-alert).
# Test: PS_JSON_FILE=<file> DRY=1 hh-bigmodel-watch.sh
# Liveness (Larry 095439), same pattern as wispr-drop/plaud-drop: ~/.local/state/pka-hh-bigmodel-watch/health.json (0644)
# {last_run, last_ok, consecutive_failures}; alert wires.conf rows vdhllmsrv01|hh-bigmodel-watch (jsonfield last_ok, 1200 s)
# and hh-bigmodel-watch-failing (failcount consecutive_failures > 2). A run is OK when /api/ps answered with valid JSON.
set -u
LOG="$HOME/Library/Logs/pka-hh-bigmodel-watch.log"
STATE="${PKA_HHWATCH_STATE:-$HOME/.local/state/pka-hh-bigmodel-watch}"
stamp() { # $1 = ok|fail
  /usr/bin/python3 - "$STATE" "$1" <<'PYEOF'
import datetime, json, os, sys, tempfile
state, result = sys.argv[1], sys.argv[2]
os.makedirs(state, mode=0o755, exist_ok=True)
path = os.path.join(state, "health.json")
try:
    old = json.load(open(path))
except Exception:
    old = {}
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
new = {"last_run": now, "last_ok": old.get("last_ok"), "consecutive_failures": int(old.get("consecutive_failures") or 0)}
if result == "ok":
    new["last_ok"], new["consecutive_failures"] = now, 0
else:
    new["consecutive_failures"] += 1
fd, tmp = tempfile.mkstemp(dir=state, prefix=".tmp-")
with os.fdopen(fd, "w") as f:
    json.dump({k: v for k, v in new.items() if v is not None}, f)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PYEOF
}
URL="${PS_URL:-http://127.0.0.1:11434/api/ps}"
if [ -n "${PS_JSON_FILE:-}" ]; then ps_json=$(cat "$PS_JSON_FILE"); else ps_json=$(/usr/bin/curl -s -m 10 "$URL") || ps_json=""; fi
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [ -z "$ps_json" ] || ! printf '%s' "$ps_json" | /usr/bin/python3 -c 'import json,sys;assert isinstance(json.load(sys.stdin).get("models"),list)' 2>/dev/null; then
  echo "$now unreachable-or-invalid $URL" >> "$LOG"; [ "${DRY:-0}" = 1 ] || stamp fail; exit 0
fi
[ "${DRY:-0}" = 1 ] || stamp ok
big=$(printf '%s' "$ps_json" | /usr/bin/python3 -c '
import json,re,sys
try: models=json.load(sys.stdin).get("models",[])
except Exception: sys.exit(0)
out=[]
for m in models:
    ps=str(m.get("details",{}).get("parameter_size",""))
    g=re.match(r"([0-9.]+)\s*B",ps)
    size=float(g.group(1)) if g else 0
    if size>=30 or re.search(r"(^|[^0-9])(3[0-9]|[4-9][0-9])b",m.get("name","")):
        out.append("%s(%s)"%(m.get("name"),ps))
print(" ".join(out))')
if [ -z "$big" ]; then echo "$now ok none" >> "$LOG"; exit 0; fi
echo "$now BIG $big" >> "$LOG"
[ "${DRY:-0}" = 1 ] && { echo "DRY would alert: $big"; exit 0; }
"$HOME/pka-alert/bin/pka-alert" --info hh-bigmodel-watch "Studio: 30B+ model op huishoud-Ollama :11434" \
  "Geladen: $big. Afspraak (Larry 093452): 35B-werk alleen op :11435. Zoek de aanvrager in ~/Library/Logs/household-ai/ollama.log." >/dev/null 2>&1 || true
exit 0
