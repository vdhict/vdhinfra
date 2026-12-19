#!/usr/bin/env python3
"""Offline tests for nas-snapshot-lock.py (inc-2026-12-18-001). No NAS, no network, no secrets.

A fake dsm.sh (Python, state in a JSON file under a temp dir) stands in for DSM; a fake pka-alert records calls.
Cases: dry-run writes nothing; run locks only recent unlocked scheduled snapshots; second run is idempotent;
a share without a recent scheduled snapshot fails with exit 1 + one alert; a lock that does not stick fails readback;
login failure exits 2 and logs the underlying (allowlisted) error. Run: python3 -I hack/ops/test-nas-snapshot-lock.py
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(HERE, "nas-snapshot-lock.py")

FAKE_DSM = r'''#!/usr/bin/env python3
import json, os, sys
st_path = os.environ["FAKE_STATE"]
st = json.load(open(st_path))
a = sys.argv[1:]
def out(x): print(json.dumps(x))
if a[0] == "login":
    if st.get("login_stderr"):  # like dsm.sh: tool errors on stderr, a code-less failure on stdout, exit 1
        sys.stderr.write(st["login_stderr"]); out({"login": "failed", "error": "1password connect"}); sys.exit(1)
    out({"login": "success" if st.get("login_ok", True) else "failed"}); sys.exit(0)
if a[0] == "logout":
    st["logouts"] = st.get("logouts", 0) + 1; json.dump(st, open(st_path, "w")); out({"logout": True}); sys.exit(0)
api, ver, method = a[1], a[2], a[3]
kv = dict(x.split("=", 1) for x in a[4:])
snaps = st["shares"].setdefault(kv["name"], [])
if method == "list":
    mode = st.get("list_mode")
    if mode == "html":
        print("<html><body>502 Bad Gateway</body></html>"); sys.exit(0)
    if mode == "no_worm_field":
        snaps = [{k: v for k, v in x.items() if k != "worm_lock"} for x in snaps]
    if mode == "data_null":
        out({"success": True, "data": None}); sys.exit(0)
    out({"success": True, "data": {"snapshots": snaps, "total": len(snaps)}})
elif method == "set":
    info = json.loads(kv["snapinfo"])
    st["writes"] = st.get("writes", 0) + 1
    for s in snaps:
        if s["time"] == kv["snapshot"] and not st.get("lock_ignored"):
            s["worm_lock"] = info["worm_lock"]; s["worm_lock_end"] = "1798172909"
    json.dump(st, open(st_path, "w")); out({"success": True})
else:
    out({"success": False, "error": {"code": 103}})
'''

FAKE_ALERT = '#!/bin/sh\necho "$@" >> "$FAKE_ALERTS"\n'


def name(t):
    return "GMT+01-" + t.astimezone(dt.timezone(dt.timedelta(hours=1))).strftime("%Y.%m.%d-%H.%M.%S")


def run(tmp, state, *args):
    sp = os.path.join(tmp, "state.json")
    json.dump(state, open(sp, "w"))
    env = dict(os.environ, NAS_LOCK_RETRY_S="0", NAS_LOCK_DSM=os.path.join(tmp, "dsm"), NAS_LOCK_ALERT=os.path.join(tmp, "alert"),
               FAKE_STATE=sp, FAKE_ALERTS=os.path.join(tmp, "alerts.log"))
    p = subprocess.run([sys.executable, "-I", JOB, *args], env=env, capture_output=True, text=True)
    return p.returncode, p.stdout, json.load(open(sp))


def alerts(tmp):
    p = os.path.join(tmp, "alerts.log")
    return open(p).read().splitlines() if os.path.exists(p) else []


def main():
    now = dt.datetime.now(dt.timezone.utc)
    fresh, old = name(now - dt.timedelta(minutes=20)), name(now - dt.timedelta(hours=30))
    base = {"shares": {"cluster": [
        {"time": fresh, "schedule_snapshot": True, "worm_lock": False},
        {"time": old, "schedule_snapshot": True, "worm_lock": False},
        {"time": name(now - dt.timedelta(minutes=5)), "schedule_snapshot": False, "worm_lock": False}],
        "AITeam": [{"time": fresh, "schedule_snapshot": True, "worm_lock": False}]}}
    fails = 0

    def check(label, cond):
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + label)
        fails += 0 if cond else 1

    with tempfile.TemporaryDirectory() as tmp:
        for f, body in (("dsm", FAKE_DSM), ("alert", FAKE_ALERT)):
            with open(os.path.join(tmp, f), "w") as fh:
                fh.write(body)
            os.chmod(os.path.join(tmp, f), 0o700)
        args = ("--share", "cluster", "--share", "AITeam")

        rc, out, st = run(tmp, json.loads(json.dumps(base)), "--dry-run", *args)
        check("dry-run exit 0", rc == 0)
        check("dry-run no writes", st.get("writes", 0) == 0)
        check("dry-run lists 2 candidates", out.count("WOULD lock") == 2)
        check("dry-run logs out", st.get("logouts") == 1)
        check("dry-run no alert", alerts(tmp) == [])

        rc, out, st = run(tmp, json.loads(json.dumps(base)), *args)
        check("run exit 0", rc == 0)
        check("run locks only recent scheduled (2 writes)", st.get("writes") == 2)
        check("old + manual snapshot untouched",
              [s["worm_lock"] for s in st["shares"]["cluster"]] == [True, False, False])
        check("run prints lock-until", out.count("locked until") == 2)
        check("run ok-stamp only", alerts(tmp) == ["--ok nas-snapshot-lock"])

        rc, out, st2 = run(tmp, st, *args)
        check("second run idempotent (0 writes)", st2.get("writes") == 2 and rc == 0)
        check("second run says already locked", out.count("already locked") == 2)

        bad = json.loads(json.dumps(base)); bad["shares"]["AITeam"] = []
        rc, out, st = run(tmp, bad, *args)
        check("missing scheduled snapshot -> exit 1", rc == 1 and "AITeam: FAIL no scheduled snapshot" in out)
        check("failure raises one alert", alerts(tmp)[-1].startswith("nas-snapshot-lock NAS snapshot lock failed"))

        ign = json.loads(json.dumps(base)); ign["lock_ignored"] = True
        rc, out, st = run(tmp, ign, *args)
        check("lock not sticking -> readback FAIL exit 1", rc == 1 and "FAIL readback" in out)

        # Argus C1: non-JSON (HTML 502) list reply -> exit 1 + alert, no writes
        for mode in ("html", "data_null"):
            m = json.loads(json.dumps(base)); m["list_mode"] = mode
            n0 = len(alerts(tmp))
            rc, out, st = run(tmp, m, *args)
            check(f"C1 {mode} list -> exit 1, 0 writes", rc == 1 and st.get("writes", 0) == 0)
            check(f"C1 {mode} list -> one failure alert", len(alerts(tmp)) == n0 + 1
                  and alerts(tmp)[-1].startswith("nas-snapshot-lock NAS snapshot lock failed"))
        # Argus C1: already locked but worm_lock_end missing (KeyError before the fix) -> FAIL, alert, no crash
        k = json.loads(json.dumps(base)); k["shares"]["AITeam"][0]["worm_lock"] = True
        n0 = len(alerts(tmp))
        rc, out, st = run(tmp, k, *args)
        check("C1 missing worm_lock_end -> exit 1 + alert, no traceback",
              rc == 1 and "AITeam: FAIL" in out and "Traceback" not in out and len(alerts(tmp)) == n0 + 1)
        # Argus C2: list without the worm_lock field -> FAIL, never a blind set
        w = json.loads(json.dumps(base)); w["list_mode"] = "no_worm_field"
        rc, out, st = run(tmp, w, *args)
        check("C2 no worm_lock field -> exit 1, 0 writes", rc == 1 and st.get("writes", 0) == 0
              and "lacks worm_lock" in out)
        rc, out, st = run(tmp, w, "--dry-run", *args)
        check("C2 dry-run also fails on missing field", rc == 1 and st.get("writes", 0) == 0)

        nl = json.loads(json.dumps(base)); nl["login_ok"] = False
        rc, out, st = run(tmp, nl, *args)
        check("login failure -> exit 2", rc == 2)
        # inc-2026-12-18-001 (19-12): the underlying error reaches the log; a curl config warning (may echo a value) not
        le = json.loads(json.dumps(base)); le["login_ok"] = False
        le["login_stderr"] = ("mise ERROR No version is set for shim: kubectl.\n"
                              "Warning: <stdin>:7: warning: 'FAKE-SECRET-VALUE' had unsupported trailing garbage\n")
        rc, out, st = run(tmp, le, *args)
        check("login failure logs underlying error, never a config warning",
              rc == 2 and "error=1password connect" in out and "No version is set for shim: kubectl" in out
              and "FAKE-SECRET-VALUE" not in out)
    print("ALL GREEN" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
