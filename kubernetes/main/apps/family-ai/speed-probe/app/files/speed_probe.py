"""Daily synthetic speed probe of the family chat (tsk-2026-11-17-107, spoor E).
Test profile only (the key of hermes-profiel-test); never a family member's profile, never real content.
  A  chat: 3 answers at the same time against the Studio model API, streamed; per answer the seconds to the first
     visible token and in total. Fails above CHAT_MAX_S total (the p95 target of the card is 20 s).
  B  upload: one synthetic PNG with a printed word to the Studio reading worker (the slow part of an upload);
     the answer must contain the printed number. Fails above READ_MAX_S or on any other outcome.
Prints status codes and seconds only, never a key, a token or a body. Exit 0 = both within the thresholds."""
import json, os, ssl, sys, threading, time, urllib.request, urllib.error

CHAT_MAX_S = float(os.environ.get("CHAT_MAX_S", "20"))
READ_MAX_S = float(os.environ.get("READ_MAX_S", "20"))
FIRST_WARN_S = 3.0
base = os.environ.get("FAMILY_LLM_BASE_URL", "https://api.bluejungle.net/v1").rstrip("/")
model = os.environ.get("FAMILY_LLM_MODEL", "")
key = os.environ.get("MODEL_API_KEY", "")
tok = os.environ.get("BIJLAGEN_TOKEN", "")
if not (key and model and tok):
    print("probe-config-onvolledig", bool(key), bool(model), bool(tok)); sys.exit(1)
ctx = ssl.create_default_context(cafile="/ca/ca.crt")

SYSTEM = ("Je bent een vriendelijke huishoudassistent die korte, duidelijke antwoorden in het Nederlands geeft. "
          "Dit is een synthetische proef; er staat geen echte informatie in. ") * 70   # ca. 3000 tokens, vast begin
QUESTIONS = ["Wat is de hoofdstad van Frankrijk? Antwoord in een zin.",
             "Hoeveel dagen heeft een week? Antwoord in een zin.",
             "Noem een kleur van de regenboog. Antwoord in een zin."]
results = {}

def chat(i):
    body = json.dumps({"model": model, "stream": True, "max_tokens": 800, "temperature": 0,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": QUESTIONS[i]}]}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    t = time.time(); first = None; ans = None; done = False; err = False
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            for line in r:
                if not line.startswith(b"data:"):
                    continue
                if b"[DONE]" in line:
                    done = True; continue
                try:
                    d = json.loads(line[5:])
                except Exception:
                    err = True; continue
                if "error" in d:
                    err = True; continue
                dl = d["choices"][0].get("delta", {})
                if first is None and (dl.get("content") or dl.get("reasoning_content")):
                    first = time.time() - t   # the model thinks first; the first sign of life
                if ans is None and dl.get("content"):
                    ans = time.time() - t     # the first word of the answer itself
            ok = r.status == 200 and ans is not None and done and not err
            results[i] = (ok, 200 if ok else r.status, first, time.time() - t, ans)
    except urllib.error.HTTPError as e:
        results[i] = (False, e.code, first, time.time() - t, ans)
    except Exception as e:
        results[i] = (False, type(e).__name__, first, time.time() - t, ans)

threads = [threading.Thread(target=chat, args=(i,)) for i in range(3)]
for th in threads: th.start()
for th in threads: th.join(70)
bad = False
for i in range(3):
    ok, st, first, tot, ans = results.get(i, (False, "geen-antwoord", None, 70.0, None))
    slow = tot > CHAT_MAX_S
    print("chat", i + 1, "status", st, "eerste_teken_s", None if first is None else round(first, 1),
          "eerste_antwoordwoord_s", None if ans is None else round(ans, 1),
          "totaal_s", round(tot, 1), "OK" if ok and not slow else "FOUT")
    bad = bad or not ok or slow
    if first is not None and first > FIRST_WARN_S:
        print("let-op eerste teken boven", FIRST_WARN_S, "s bij chat", i + 1)

import base64
png = base64.b64decode(open("/scripts/proef.b64").read())
req = urllib.request.Request("https://bijlagen.bluejungle.net/transcribe", data=png, method="POST",
                             headers={"Authorization": "Bearer " + tok, "Content-Type": "image/png"})
t = time.time()
try:
    with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
        text = json.loads(r.read()).get("text", "")
        sec = time.time() - t
        found = "4417" in text
        okr = r.status == 200 and found and sec <= READ_MAX_S
        print("lezen status", r.status, "cijfer_gevonden", found, "totaal_s", round(sec, 1), "OK" if okr else "FOUT")
        bad = bad or not okr
except urllib.error.HTTPError as e:
    print("lezen http-fout", e.code, "totaal_s", round(time.time() - t, 1)); bad = True
except Exception as e:
    print("lezen fout", type(e).__name__, "totaal_s", round(time.time() - t, 1)); bad = True
sys.exit(1 if bad else 0)
