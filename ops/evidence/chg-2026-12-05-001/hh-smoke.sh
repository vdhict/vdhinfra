#!/bin/sh
# Smoke test for one Ollama port: each named model loads, answers a fixed neutral prompt with 1 token, unloads.
# Synthetic prompt only. Prints: model, http, done_reason, latency_ms, load_ms, memory free %. Exit 1 on any failure.
PORT="${PORT:-11434}"
MODELS="${MODELS:-qwen3-vl:8b qwen3.5:9b qwen3.8:27b qwen3:30b-a3b qwen3.6:35b-a3b-mtp-q4_K_M qwen3.6:35b-a3b-mtp-64k glm-ocr:pin-89d735dd}"
rc=0
echo "utc $(date -u +%FT%TZ) port $PORT version $(curl -s -m 3 127.0.0.1:$PORT/api/version)"
for m in $MODELS; do
  body=$(printf '{"model":"%s","prompt":"Reply with the single word OK.","stream":false,"think":false,"keep_alive":0,"options":{"num_predict":1,"temperature":0,"seed":1}}' "$m")
  t0=$(/usr/bin/python3 -c 'import time;print(int(time.time()*1000))')
  out=$(curl -s -m 300 -w '\n%{http_code}' -H 'Content-Type: application/json' -d "$body" "127.0.0.1:$PORT/api/generate")
  t1=$(/usr/bin/python3 -c 'import time;print(int(time.time()*1000))')
  code=$(printf '%s' "$out" | tail -1)
  verdict=$(printf '%s' "$out" | sed '$d' | /usr/bin/python3 -I -c '
import json,sys
try:
    r=json.load(sys.stdin)
except Exception:
    print("FAIL badjson"); sys.exit()
if r.get("error"): print("FAIL error=" + str(r["error"])[:120]); sys.exit()
ok = r.get("done") is True and r.get("eval_count",0) >= 1
print(("OK" if ok else "FAIL") + " done_reason=%s eval_count=%s load_ms=%d resp_len=%d" % (r.get("done_reason"), r.get("eval_count"), r.get("load_duration",0)//1000000, len(r.get("response",""))))')
  mem=$(memory_pressure 2>/dev/null | awk -F': ' '/free percentage/{print $2}')
  echo "model $m http $code latency_ms $((t1-t0)) $verdict mem_free $mem"
  case "$code:$verdict" in 200:OK*) ;; *) rc=1 ;; esac
done
sleep 2
echo "ps_after $(curl -s -m 5 127.0.0.1:$PORT/api/ps)"
echo "SMOKE rc=$rc"
exit $rc
