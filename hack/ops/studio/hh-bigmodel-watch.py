#!/usr/bin/python3 -I
# pka:summary=Every 5 min: find 30B+ loads on the household Ollama :11434 (its log since the last run + /api/ps), unload what is still loaded (keep_alive 0), one silent team alert
# tsk-2026-11-22-121 (Larry 093452): all 35B work runs on local-bench :11435; :11434 keeps only smaller models.
# wq-441 (2026-12-17): the 5-min /api/ps poll alone was blind to short loads (13 household-chat loads of ~60 s each on
# 16-12 19:23-19:58 all read "ok none"), so the household Ollama log is now scanned from a stored byte offset too.
#
# What it does, per run:
#   1. Log scan: new lines of the household Ollama log (~/Library/Logs/household-ai/ollama.log) since the stored offset.
#      A load is a `msg="template selection" model=...` line (one per runner start, MLX and llama-server alike).
#      Big = name household-chat/qwen4, or a 30-99b tag in the name, or parameter_size >= 30B from /api/show (read-only).
#      Loads within SMOKE_GRACE_S after a household restart at 03:00-05:00 local are the ollama-autoupdate smoke
#      (keep_alive 0 itself): counted, not alerted.
#   2. /api/ps: every big model still loaded is unloaded with POST /api/generate {"model":m,"keep_alive":0} and no
#      prompt (Ollama's unload form). Only models /api/ps lists are unloaded, so the call never loads anything new.
#      No process is ever killed or restarted.
#   3. At most ONE alert per run: pka-alert --info (team channel, ntfy priority 2 = no sound; pka-alert clamps
#      23:00-07:00 anyway). Model names and counts only, never request content.
#   4. Counters in health.json: loads_seen_total, smoke_loads_total, unloads_total, last_load_at, last_load_models,
#      next to the liveness fields the alert wires read (last_run, last_ok, consecutive_failures).
# Never touches the bench :11435 or MTPLX: the port is a constant and a log path under local-bench is refused.
# First run (no offset): the offset is set to the end of the log; history is not alerted.
#
# Test: /usr/bin/python3 -I hack/ops/studio/test_hh_bigmodel_watch.py   Dry run: DRY=1 (prints, no unload/alert/state).
# Test hooks: HHWATCH_CURL, HHWATCH_ALERT, HHWATCH_OLLAMA_LOG, HHWATCH_LOG, PKA_HHWATCH_STATE, PS_JSON_FILE.
# Rollback: the previous hh-bigmodel-watch.sh (git revert); the state dir keeps working (extra keys are ignored).
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HOME = os.environ.get("HOME", "")
PORT = 11434  # constant on purpose: never the bench :11435, never MTPLX :8765
BASE = "http://127.0.0.1:%d" % PORT
LOG = os.environ.get("HHWATCH_LOG", os.path.join(HOME, "Library/Logs/pka-hh-bigmodel-watch.log"))
OLLAMA_LOG = os.environ.get("HHWATCH_OLLAMA_LOG", os.path.join(HOME, "Library/Logs/household-ai/ollama.log"))
STATE = os.environ.get("PKA_HHWATCH_STATE", os.path.join(HOME, ".local/state/pka-hh-bigmodel-watch"))
CURL = os.environ.get("HHWATCH_CURL", "/usr/bin/curl")
ALERT = os.environ.get("HHWATCH_ALERT", os.path.join(HOME, "pka-alert/bin/pka-alert"))
DRY = os.environ.get("DRY") == "1"
SMOKE_GRACE_S = 1500  # ollama-autoupdate SMOKE_BUDGET_S 1200 + margin
SMOKE_HOURS = (3, 5)  # ollama-autoupdate HH_WINDOW [3, 5)
MAX_SCAN = 32 * 1024 * 1024  # one run never reads more than this; the rest waits for the next run
WATCH_NAMES = re.compile(r"^(household-chat|qwen4)(:|$)")
BIG_TAG = re.compile(r"(^|[^0-9])(3[0-9]|[4-9][0-9])b")
LOAD_RE = re.compile(r'^time=(\S+) .*msg="template selection" model=(\S+)')
RESTART_RE = re.compile(r'^time=(\S+) .*msg="server config"')
SAFE_NAME = re.compile(r"^[A-Za-z0-9._:/-]{1,80}$")  # Argus C2: only plain model names reach the alert text


def safe(name):
    return name if SAFE_NAME.match(name) else "?"


def now_aware():
    t = os.environ.get("HHWATCH_NOW")  # test hook: ISO time with offset
    return datetime.datetime.fromisoformat(t) if t else datetime.datetime.now(datetime.timezone.utc)


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(line):
    if DRY:
        print(line)
        return
    with open(LOG, "a") as f:
        f.write("%s %s\n" % (now_utc(), line))


def curl(path, body=None):
    argv = [CURL, "-s", "-m", "10", BASE + path]
    if body is not None:
        argv += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=20)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:  # noqa: BLE001 - unreachable or invalid is "no answer"
        return None


def short(name):
    return name.split("/")[-1]


_size_cache = {}


def param_b(name):
    """parameter_size in billions from /api/show (read-only, never loads), 0 if unknown."""
    if name not in _size_cache:
        d = curl("/api/show", {"model": name}) or {}
        g = re.match(r"([0-9.]+)\s*B", str((d.get("details") or {}).get("parameter_size", "")))
        _size_cache[name] = float(g.group(1)) if g else 0.0
    return _size_cache[name]


def is_big(name, details=None):
    n = short(name)
    if WATCH_NAMES.match(n) or BIG_TAG.search(n):
        return True
    if details is not None:
        g = re.match(r"([0-9.]+)\s*B", str(details.get("parameter_size", "")))
        if g and float(g.group(1)) >= 30:
            return True
    return param_b(n) >= 30


def parse_ts(s):
    try:
        return datetime.datetime.fromisoformat(s)
    except ValueError:
        return None


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def write_json(path, obj):
    os.makedirs(STATE, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def scan_log(off_state):
    """Return (loads, smoke, new_offset_state). loads/smoke: lists of (ts, name)."""
    try:
        st = os.stat(OLLAMA_LOG)
    except OSError:
        return [], [], off_state
    ino, size = st.st_ino, st.st_size
    if not off_state or "offset" not in off_state:
        return [], [], {"inode": ino, "offset": size, "restart_at": None}  # first run: start at the end
    pos = off_state["offset"]
    if off_state.get("inode") != ino or size < pos:
        pos = 0  # rotated or truncated: read the new file from the start
    with open(OLLAMA_LOG, "rb") as f:
        f.seek(pos)
        remaining = size
        remaining -= pos
        chunk = f.read(remaining if remaining < MAX_SCAN else MAX_SCAN)
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], [], {"inode": ino, "offset": pos, "restart_at": off_state.get("restart_at")}
    restart_at = parse_ts(off_state["restart_at"]) if off_state.get("restart_at") else None
    loads, smoke = [], []
    for raw in chunk[:end + 1].decode("utf-8", "replace").splitlines():
        m = RESTART_RE.match(raw)
        if m:
            when = parse_ts(m.group(1))
            in_window = bool(when) and SMOKE_HOURS[0] <= when.hour < SMOKE_HOURS[1]
            restart_at = when if in_window else None
            continue
        m = LOAD_RE.match(raw)
        if not m:
            continue
        t, name = parse_ts(m.group(1)), short(m.group(2))
        if not is_big(name):
            continue
        if restart_at and t and 0 <= (t - restart_at).total_seconds() <= SMOKE_GRACE_S:
            smoke.append((m.group(1), name))
        else:
            loads.append((m.group(1), name))
    new = {"inode": ino, "offset": pos + end + 1,
           "restart_at": restart_at.isoformat() if restart_at else None}
    return loads, smoke, new


def main():
    if "local-bench" in os.path.abspath(OLLAMA_LOG) or "11435" in OLLAMA_LOG:
        log("REFUSED log path %s is not the household log" % OLLAMA_LOG)
        return 0
    health_path = os.path.join(STATE, "health.json")
    off_path = os.path.join(STATE, "log-offset.json")
    health = read_json(health_path, {})
    loads, smoke, new_off = scan_log(read_json(off_path, {}))

    if os.environ.get("PS_JSON_FILE"):
        ps = read_json(os.environ["PS_JSON_FILE"], None)
    else:
        ps = curl("/api/ps")
    ps_ok = isinstance(ps, dict) and isinstance(ps.get("models"), list)
    big_loaded, unloaded, smoke_loaded = [], [], []
    # Argus C1: inside the autoupdate grace after a 03:00-05:00 household restart the smoke owns :11434 (keep_alive 0
    # itself): a still-listed big model is counted as smoke, not unloaded and not alerted.
    ra = parse_ts(new_off["restart_at"]) if new_off.get("restart_at") else None
    in_grace = bool(ra and 0 <= (now_aware() - ra).total_seconds() <= SMOKE_GRACE_S)
    if ps_ok:
        for m in ps["models"]:
            name = m.get("name") or m.get("model") or ""
            if name and is_big(name, m.get("details") or {}):
                (smoke_loaded if in_grace else big_loaded).append(short(name))
        for name in big_loaded:
            if DRY:
                print("DRY would unload %s on :%d" % (name, PORT))
                continue
            r = curl("/api/generate", {"model": name, "keep_alive": 0})
            unloaded.append(name if r is not None else name + "(no answer)")

    load_names = sorted({n for _, n in loads})
    if smoke_loaded:
        log("SMOKE-PS %s still loaded inside autoupdate grace: no unload, no alert" % " ".join(smoke_loaded))
    if smoke:
        log("SMOKE %d autoupdate load(s) %s" % (len(smoke), " ".join(sorted({n for _, n in smoke}))))
    if loads:
        log("LOAD %d since last run: %s" % (len(loads), " ".join(load_names)))
    if big_loaded:
        log("BIG %s -> unload %s" % (" ".join(big_loaded), " ".join(unloaded) or "(dry)"))
    if not ps_ok:
        log("unreachable-or-invalid %s/api/ps" % BASE)
    elif not loads and not big_loaded:
        log("ok none")

    if loads or big_loaded:
        body = "Sinds vorige run geladen: %s. Nog geladen: %s. Ontladen: %s. Afspraak (Larry 093452): 35B-werk alleen op :11435." % (
            ", ".join("%s x%d" % (safe(n), sum(1 for _, x in loads if x == n)) for n in load_names) or "-",
            ", ".join(safe(n) for n in big_loaded) or "-",
            ", ".join(safe(n.replace("(no answer)", "")) + ("(no answer)" if n.endswith("(no answer)") else "")
                      for n in unloaded) or "-")
        if DRY:
            print("DRY would alert: " + body)
        else:
            subprocess.run([ALERT, "--info", "hh-bigmodel-watch", "Studio: 30B+ model op huishoud-Ollama :11434", body],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)

    if DRY:
        return 0
    t = now_utc()
    health = {
        "last_run": t,
        "last_ok": t if ps_ok else health.get("last_ok"),
        "consecutive_failures": 0 if ps_ok else int(health.get("consecutive_failures") or 0) + 1,
        "loads_seen_total": int(health.get("loads_seen_total") or 0) + len(loads),
        "smoke_loads_total": int(health.get("smoke_loads_total") or 0) + len(smoke) + len(smoke_loaded),
        "unloads_total": int(health.get("unloads_total") or 0) + len(unloaded),
        "last_load_at": loads[-1][0] if loads else health.get("last_load_at"),
        "last_load_models": load_names or health.get("last_load_models"),
    }
    write_json(health_path, {k: v for k, v in health.items() if v is not None})
    write_json(off_path, new_off)
    return 0


if __name__ == "__main__":
    sys.exit(main())
