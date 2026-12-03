#!/usr/bin/env python3
"""chg-2026-11-28-114 step 2: run hack/ops/chg-2026-11-28-114-step2-probe.py in the open-webui pod and write write-once evidence.

  chg-2026-11-28-114-step2-run.py <evidence-file> family                  p1..p4, temporary accounts (before AND after the push)
  chg-2026-11-28-114-step2-run.py <evidence-file> test <amp.xlsx> <ole.bin>  team test adult session (after the push only)
  chg-2026-11-28-114-step2-run.py <evidence-file> test2 <amp.xlsx> <ole.bin> same + round 2 (a4fcc07): OLE/truncated JPEG as .jpg, sign photos, Codex 4/5 cases
  chg-2026-11-28-114-step2-run.py <evidence-file> test3 <amp.xlsx> <ole.bin> <fixture-dir>  round 3 (569af71): + OLE as .doc, OCR-gate photo fixtures
  ... test4 <amp.xlsx> <ole.bin> <fixture-dir>  round 4 (d528aa4): all worksheets OCR, board recorded, OLE without a name

The probe, its mode and (test only) the session token travel as ONE JSON document on kubectl's stdin: never on argv, never
printed. The token is read from ~/.config/family-ai-eval/schermtest-sessies.json (written by -sessions.sh mint).
Around the run: pod name/uid, restartCount, last termination reason, cgroup memory.current/memory.peak vs the limit.
Exit 0 only when every probe is GREEN and the pod did not restart or OOM. AGR-109: tests are the gate.
"""
import base64, datetime, json, os, subprocess, sys

NS = "family-ai"
HERE = os.path.dirname(os.path.abspath(__file__))
FAMILY = ["owui-profiel-1", "owui-profiel-2", "owui-profiel-3", "owui-profiel-4"]
BOOT = "import json,sys; D=json.load(sys.stdin); exec(compile(D['script'],'step2-probe','exec'),{'D':D,'__name__':'__main__'})"


def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout.strip()


def pod():
    return sh("kubectl", "-n", NS, "get", "pod", "-l", "app.kubernetes.io/name=open-webui", "-o", "jsonpath={.items[0].metadata.name}")


def state(p):
    st = json.loads(sh("kubectl", "-n", NS, "get", "pod", p, "-o", "json") or "{}")
    c = [x for x in st.get("status", {}).get("containerStatuses", []) if x["name"] == "app"][0]
    lim = [x for x in st["spec"]["containers"] if x["name"] == "app"][0]["resources"]["limits"]["memory"]
    mem = sh("kubectl", "-n", NS, "exec", p, "-c", "app", "--", "cat", "/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.peak").split()
    return {"pod": p, "uid": st["metadata"]["uid"][:8], "restarts": c["restartCount"],
            "last_term": ((c.get("lastState") or {}).get("terminated") or {}).get("reason"),
            "mem_current_mib": int(mem[0]) // 2**20 if mem else None, "mem_peak_mib": int(mem[1]) // 2**20 if len(mem) > 1 else None,
            "limit": lim}


def main():
    ev, mode = sys.argv[1], sys.argv[2]
    if os.path.exists(ev):
        sys.exit(f"evidence {ev} exists (write-once)")
    script = open(os.path.join(HERE, "chg-2026-11-28-114-step2-probe.py"), encoding="utf-8").read()
    out = open(ev, "x", encoding="utf-8")

    def w(line):
        print(line, flush=True); out.write(line + "\n"); out.flush()

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    w(f"# chg-2026-11-28-114 step 2 canary mode={mode} {stamp} (date -u). k8s-engineer. Synthetic files only; counts/status only, "
      f"no file or model text, no token. Probe sha256 {sh('shasum', '-a', '256', os.path.join(HERE, 'chg-2026-11-28-114-step2-probe.py'))[:16]}. "
      "AGR-109: tests are the gate.")
    p = pod()
    before = state(p)
    w("pod before " + json.dumps(before))
    runs = []
    if mode in ("family", "family5", "family7"):
        for g in FAMILY:
            fxf = {}
            if mode in ("family5", "family7"):
                fxf = {"ole.bin": base64.b64encode(open(sys.argv[3], "rb").read()).decode()}
            runs.append({"script": script, "mode": "family", "group": g, "token": "", "fixtures": fxf, "ronde": {"family5": 5, "family7": 7}.get(mode, 1)})
    elif mode in ("test", "test2", "test3", "test4", "test5", "test6", "test7"):
        amp, ole = sys.argv[3], sys.argv[4]
        sess = json.load(open(os.path.expanduser("~/.config/family-ai-eval/schermtest-sessies.json")))
        tok = (sess.get("volwassen") or {}).get("token") or ""
        if not tok:
            w("FAIL no test-adult session (run -sessions.sh mint first)"); sys.exit(1)
        fx = {"amp_4mb_d8.xlsx": base64.b64encode(open(amp, "rb").read()).decode(),
              "ole.bin": base64.b64encode(open(ole, "rb").read()).decode()}
        w(f"fixtures amp_4mb_d8.xlsx sha256 {sh('shasum', '-a', '256', amp)[:16]}, ole.bin sha256 {sh('shasum', '-a', '256', ole)[:16]}")
        photos = {}
        if mode in ("test3", "test4", "test5", "test6", "test7"):
            fxd = sys.argv[5]
            meta = json.load(open(os.path.join(fxd, "fixtures.json")))
            for k, v in meta.items():
                photos[k] = {"kind": v["kind"], "words": v["words"],
                             "png": base64.b64encode(open(os.path.join(fxd, k + ".png"), "rb").read()).decode()}
            w(f"photo fixtures {len(photos)} from {os.path.basename(fxd)}, fixtures.json sha256 {sh('shasum', '-a', '256', os.path.join(fxd, 'fixtures.json'))[:16]}")
        runs.append({"script": script, "mode": "test", "group": "owui-profiel-test", "token": tok, "fixtures": fx, "photos": photos,
                     "ronde": {"test": 1, "test2": 2, "test3": 3, "test4": 4, "test5": 5, "test6": 6, "test7": 7}[mode]})
        tok = None
    else:
        sys.exit("mode family | family5|family7 <ole.bin> | test | test2 | test3 | test4 | test5 | test6 | test7")
    red = 0
    for r in runs:
        res = subprocess.run(["kubectl", "-n", NS, "exec", "-i", p, "-c", "app", "--", "python3", "-I", "-B", "-c", BOOT],
                             input=json.dumps(r), capture_output=True, text=True)
        r["token"] = None
        for line in res.stdout.splitlines():
            if line.startswith(("PASS", "FAIL", "RESULT")):
                w("  " + line)
        if res.returncode != 0:
            red = 1
            w(f"  probe exit {res.returncode}" + (" (stderr suppressed, %d lines)" % len(res.stderr.splitlines()) if res.stderr else ""))
    after = state(pod())
    w("pod after  " + json.dumps(after))
    same = after["pod"] == before["pod"] and after["uid"] == before["uid"] and after["restarts"] == before["restarts"]
    oom = after["last_term"] == "OOMKilled"
    w(("PASS" if same and not oom else "FAIL") + f" pod unchanged (no restart, no OOMKill): same={same} oom={oom}")
    w("RESULT " + ("GREEN" if not red and same and not oom else "RED"))
    sys.exit(0 if not red and same and not oom else 1)


if __name__ == "__main__":
    main()
