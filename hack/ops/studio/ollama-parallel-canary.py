#!/usr/bin/env python3
# chg-2026-12-15-004: synthetic load probe for an Ollama instance on the Studio (no family or client content).
#   bench:  ollama-parallel-canary.py bench <port> <model> <n_concurrent> [num_predict] [num_ctx]
#   mem:    ollama-parallel-canary.py mem
# Prints one JSON line. Run with python3 -I.
import json, subprocess, sys, threading, time, urllib.request

PROMPTS = [
    "Explain in about 250 words how a heat pump moves heat from outside air into a house.",
    "Describe in about 250 words how a bicycle gear system trades speed for force.",
    "Write about 250 words on how a sourdough starter is kept alive and fed.",
    "Explain in about 250 words how tides are caused by the moon and the sun.",
]

def mem():
    def sysctl(k):
        return subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
    swap = sysctl("vm.swapusage")  # total = X  used = Y  free = Z
    used_mb = float(swap.split("used =")[1].split("M")[0])
    level = int(sysctl("kern.memorystatus_vm_pressure_level") or 0)  # 1 normal, 2 warn, 4 critical
    free_pct = subprocess.run(["memory_pressure", "-Q"], capture_output=True, text=True).stdout.strip().splitlines()[-1]
    vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    pages = {l.split(":")[0]: int(l.split(":")[1].strip().rstrip(".")) for l in vm.splitlines()[1:] if l.count(":") == 1 and l.split(":")[1].strip().rstrip(".").isdigit()}
    ps = 16384
    return {"swap_used_mb": used_mb, "pressure_level": level, "free_pct": int(free_pct.split(":")[1].strip().rstrip("%")),
            "free_gib": round(sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable")) * ps / 2**30, 1),
            "compressed_gib": round(pages.get("Pages occupied by compressor", 0) * ps / 2**30, 1),
            "wired_gib": round(pages.get("Pages wired down", 0) * ps / 2**30, 1)}

def one(port, model, prompt, num_predict, num_ctx, out, i):
    body = json.dumps({"model": model, "prompt": prompt, "stream": False,
                       "options": {"temperature": 0, "seed": 7, "num_predict": num_predict, "num_ctx": num_ctx}}).encode()
    req = urllib.request.Request("http://127.0.0.1:%d/api/generate" % port, data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            d = json.load(r)
        out[i] = {"ok": True, "lat_s": round(time.time() - t0, 2), "eval_count": d.get("eval_count", 0),
                  "eval_tps": round(d.get("eval_count", 0) / max(d.get("eval_duration", 1), 1) * 1e9, 1)}
    except Exception as e:
        out[i] = {"ok": False, "lat_s": round(time.time() - t0, 2), "err": type(e).__name__}

def bench(port, model, n, num_predict, num_ctx):
    out = [None] * n
    peak = {"free_gib_min": 999.0, "swap_used_mb_max": 0.0, "pressure_level_max": 0}
    done = threading.Event()
    def sampler():
        while not done.is_set():
            m = mem()
            peak["free_gib_min"] = min(peak["free_gib_min"], m["free_gib"])
            peak["swap_used_mb_max"] = max(peak["swap_used_mb_max"], m["swap_used_mb"])
            peak["pressure_level_max"] = max(peak["pressure_level_max"], m["pressure_level"])
            done.wait(1.0)
    s = threading.Thread(target=sampler); s.start()
    t0 = time.time()
    # long mode (num_ctx >= 16384): fill ~75% of the window with neutral filler so the KV cache is really used.
    filler = ""
    if num_ctx >= 16384:
        filler = ("The river flows past the old mill and the stones are grey and smooth. " * int(num_ctx * 0.75 / 16)) + "\n\n"
    ts = [threading.Thread(target=one, args=(port, model, ("[%d] " % i) + filler + PROMPTS[i % len(PROMPTS)], num_predict, num_ctx, out, i)) for i in range(n)]
    for t in ts: t.start()
    for t in ts: t.join()
    wall = time.time() - t0
    done.set(); s.join()
    lats = sorted(r["lat_s"] for r in out)
    p95 = lats[min(len(lats) - 1, int(round(0.95 * (len(lats) - 1))))]
    toks = sum(r.get("eval_count", 0) for r in out)
    return {"port": port, "model": model, "n": n, "ok": sum(r["ok"] for r in out), "wall_s": round(wall, 2),
            "total_tps": round(toks / wall, 1), "p95_lat_s": p95, "per_req": out, "peak": peak}

if __name__ == "__main__":
    if sys.argv[1] == "mem":
        print(json.dumps(mem()))
    elif sys.argv[1] == "bench":
        port, model, n = int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
        num_predict = int(sys.argv[5]) if len(sys.argv) > 5 else 256
        num_ctx = int(sys.argv[6]) if len(sys.argv) > 6 else 8192
        print(json.dumps(bench(port, model, n, num_predict, num_ctx)))
    else:
        sys.exit("usage: bench <port> <model> <n> [num_predict] [num_ctx] | mem")
