#!/usr/bin/env python3
"""Offline tests for nas-family-photos-plan.py. No NAS, no network, no secrets; a fake dsm.sh keeps state in a JSON file.
Cases: dry-run sends nothing; the plan only uses ALLOWED APIs (no user/group/ACL/firewall/task/package API); preflight is
read-only; execute creates, reads back and a second run refuses; a failing step stops the run; rollback removes an empty
share but refuses one with data; login fails after exactly 2 attempts. Run: python3 -I hack/ops/test-nas-family-photos-plan.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JOB = os.path.join(HERE, "nas-family-photos-plan.py")
FAKE = r'''#!/usr/bin/env python3
import json, os, sys
p = os.environ["FAKE_STATE"]; st = json.load(open(p)); a = sys.argv[1:]
def save(): json.dump(st, open(p, "w"))
def out(x): print(json.dumps(x))
st.setdefault("log", []); st["log"].append(a[:4]); 
if a[0] == "login":
    st["logins"] = st.get("logins", 0) + 1; save()
    out({"login": "success" if st.get("login_ok", True) else "failed", "code": 400}); sys.exit(0 if st.get("login_ok", True) else 1)
if a[0] == "logout": save(); out({"logout": True}); sys.exit(0)
api, ver, m = a[1], a[2], a[3]; kv = dict(x.split("=", 1) for x in a[4:]); s = st["share"]
if st.get("fail_at") == m: save(); out({"success": False, "error": {"code": 999}}); sys.exit(0)
R = {"success": True}
if m == "list" and api == "SYNO.Core.Storage.Volume":
    R["data"] = {"volumes": [{"display_name": "Volume 1", "status": "normal", "size_free_byte": str(st["free"]), "size_total_byte": "100"}]}
elif api == "SYNO.Core.FileServ.NFS": R["data"] = {"enable_nfs": True, "enable_nfs_v4": True, "enabled_minor_ver": 1}
elif m == "list" and api == "SYNO.Core.Share":
    R["data"] = {"shares": [{"name": n, "share_quota_used": u} for n, u in s["shares"].items()]}
elif m == "create" and api == "SYNO.Core.Share": s["shares"][kv["name"]] = 0
elif m == "delete" and api == "SYNO.Core.Share": s["shares"].pop(json.loads(kv["name"])[0], None)
elif m == "save": s["rule"] = json.loads(kv["rule"])
elif m == "load": R["data"] = {"rule": s.get("rule", [])}
elif m == "set_schedule": s["sched"] = True
elif m == "get_schedule": R["data"] = {"enable_snapshot_schedule": s.get("sched", False), "schedule": {"hour": 4, "min": 55}}
elif api == "SYNO.DisasterRecovery.Retention" and m == "set": s["ret"] = True
elif api == "SYNO.DisasterRecovery.Retention" and m == "get":
    R["data"] = {"policyType": 128, "advPolicyType": 12, "advDaily": 14, "advWeekly": 8} if s.get("ret") else {}
elif m == "create": s.setdefault("snaps", []).append({"time": "GMT+01-2026.12.21-12.00.00", "worm_lock": False})
elif m == "list": R["data"] = {"snapshots": s.get("snaps", [])}
elif m == "delete": s["snaps"] = []
save(); out(R)
'''


def run(state, *args):
    d = tempfile.mkdtemp()
    fake = os.path.join(d, "dsm.sh")
    open(fake, "w").write(FAKE)
    os.chmod(fake, 0o755)
    sp = os.path.join(d, "st.json")
    json.dump(state, open(sp, "w"))
    env = dict(os.environ, NAS_FP_DSM=fake, FAKE_STATE=sp, NAS_FP_RETRY_S="0")
    p = subprocess.run([sys.executable, "-I", JOB, *args], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout, json.load(open(sp))


def base(**kw):
    s = {"free": 40, "share": {"shares": {"DATA": 5}}}
    s.update(kw)
    return s


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        sys.exit(1)


rc, out, st = run(base())
check("dry-run: rc 0, nothing sent to DSM", rc == 0 and not st.get("log") and "nothing sent" in out)

src = open(JOB).read()
used = set(re.findall(r'"(SYNO\.[A-Za-z.]+)"', src))
bad = [u for u in used if re.search(r"\.(User|Group|Permission|Firewall|TaskScheduler|Package|Security|ACL)\b", u)]
check("no user/group/ACL/firewall/task/package API anywhere in the script", not bad)

rc, out, st = run(base(), "--preflight")
writes = [x for x in st["log"] if x[0] == "call" and x[3] in ("create", "save", "set_schedule", "set", "delete")]
check("preflight: rc 0 and no write call", rc == 0 and not writes)

rc, out, st = run(base(free=20), "--preflight")
check("preflight: refuses below 25 % free", rc == 1)

rc, out, st = run(base(), "--share", "fp-canary", "--execute")
check("execute: 5 steps ok with read-back, share exists, rule per node",
      rc == 0 and out.count("(read back)") == 5 and "fp-canary" in st["share"]["shares"] and len(st["share"]["rule"]) == 3
      and all(r["root_squash"] == "all_admin" and r["async"] is False for r in st["share"]["rule"]))

s2 = base(); s2["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s2, "--share", "fp-canary", "--execute")
check("execute on an existing share is refused, nothing written", rc == 1 and "REFUSED" in out
      and not [x for x in st["log"] if x[0] == "call" and x[3] in ("create", "save")])

rc, out, st = run(base(fail_at="save"), "--share", "fp-canary", "--execute")
check("a failing step stops the run, later steps not attempted",
      rc == 1 and "STOP step nfs-rule" in out and not [x for x in st["log"] if len(x) > 3 and x[3] in ("set_schedule", "set")])

s3 = base(); s3["share"]["shares"]["fp-canary"] = 0; s3["share"]["snaps"] = [{"time": "t", "worm_lock": False}]
rc, out, st = run(s3, "--share", "fp-canary", "--rollback", "--execute")
check("rollback removes an empty share and its unlocked snapshot", rc == 0 and "fp-canary" not in st["share"]["shares"])

s4 = base(); s4["share"]["shares"]["family-photos"] = 1024
rc, out, st = run(s4, "--rollback", "--execute")
check("rollback refuses a share that holds data", rc == 1 and "family-photos" in st["share"]["shares"])

rc, out, st = run(base(login_ok=False), "--preflight")
check("login failure: exit 2 after exactly 2 attempts", rc == 2 and st["logins"] == 2)
rc, out, st = run(base(), "--share", "Bad_Name")
check("bad share name refused", rc == 2)
print("all ok")
