"""Studio inference probe (wq-184, tsk-2026-11-28-202): one 1-token chat completion against the Studio model API.
Exit 0 = the model answered (HTTP 200 with a choices list) within 30 s; exit 1 = anything else.
Prints status and seconds only, never the key or any body. The alert (PrometheusRule studio-probe) fires when no
run has succeeded for 3.5 minutes, i.e. after about 3 failed minutes."""
import json, os, ssl, sys, time, urllib.request, urllib.error

url = os.environ.get("FAMILY_LLM_BASE_URL", "https://api.bluejungle.net/v1").rstrip("/") + "/chat/completions"
model = os.environ.get("FAMILY_LLM_MODEL", "")
key = os.environ.get("MODEL_API_KEY", "")
if not key or not model:
    print("probe-config-onvolledig", bool(key), bool(model)); sys.exit(1)
ctx = ssl.create_default_context(cafile="/ca/ca.crt")
body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Zeg alleen: ok"}],
                   "max_tokens": 8, "stream": False}).encode()
req = urllib.request.Request(url, data=body, method="POST",
                             headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
t = time.time()
try:
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
        d = json.loads(r.read())
        el = time.time() - t
        # The 30 s urlopen timeout is per blocking read, not in total: enforce the total here, so a slow
        # answer is a failure even now the Job deadline is 150 s to cover an image pull (tsk-2026-12-17-905).
        ok = r.status == 200 and isinstance(d.get("choices"), list) and len(d["choices"]) > 0 and el <= 30
        print("status", r.status, "choices", ok, "seconden", round(el, 1)); sys.exit(0 if ok else 1)
except urllib.error.HTTPError as e:
    print("http-fout", e.code, "seconden", round(time.time() - t, 1)); sys.exit(1)
except Exception as e:
    print("fout", type(e).__name__, "seconden", round(time.time() - t, 1)); sys.exit(1)
