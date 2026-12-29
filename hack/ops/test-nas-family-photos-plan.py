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
st.setdefault("log", []); st["log"].append(a[:4] + [x for x in a[4:] if x.startswith("name=") or x.startswith("share_name=")])
if a[0] == "login":
    st["logins"] = st.get("logins", 0) + 1; save()
    out({"login": "success" if st.get("login_ok", True) else "failed", "code": st.get("login_code", 400)}); sys.exit(0 if st.get("login_ok", True) else 1)
if a[0] == "logout": save(); out({"logout": True}); sys.exit(0)
api, ver, m = a[1], a[2], a[3]; kv = dict(x.split("=", 1) for x in a[4:]); s = st["share"]
if st.get("fail_at") == m: save(); out({"success": False, "error": {"code": 999}}); sys.exit(0)
if st.get("fail_list") == api and m == "list": save(); out({"success": False, "error": {"code": 999}}); sys.exit(0)
s.setdefault("rules", {}); s.setdefault("snaps", [])
R = {"success": True}
if m == "list" and api == "SYNO.Core.Storage.Volume":
    R["data"] = {"volumes": [] if st.get("no_volume") else [{"display_name": "Volume 1", "status": "normal", "size_free_byte": str(st["free"]), "size_total_byte": str(st.get("total", 100))}]}
elif api == "SYNO.Core.FileServ.NFS": R["data"] = {"enable_nfs": True, "enable_nfs_v4": True, "enabled_minor_ver": 1}
elif m == "list" and api == "SYNO.Core.Share":
    rows = []
    for n, u in s["shares"].items():
        row = {"name": n}
        if not st.get("no_usage_field"): row["share_quota_used"] = u
        rows.append(row)
    if "additional" in " ".join(a) and st.get("usage_seq") and "family-photos" not in s["shares"]:
        i = st.get("quota_calls", 0); st["quota_calls"] = i + 1
        for r in rows:
            if r["name"] == "fp-canary": r["share_quota_used"] = st["usage_seq"][min(i, len(st["usage_seq"]) - 1)]
    R["data"] = {"shares": rows}
elif m == "create" and api == "SYNO.Core.Share":
    s["shares"][kv["name"]] = 0
    s["desc"] = json.loads(kv["shareinfo"])["desc"]
    if st.get("tamper") == "create": s["rules"]["DATA"] = [{"client": "tampered"}]
elif m == "delete" and api == "SYNO.Core.Share":
    s["shares"].pop(json.loads(kv["name"])[0], None)
    if st.get("tamper") == "delete": s["rules"]["DATA"] = [{"client": "tampered"}]
elif m == "save":
    if not (st.get("nosave") and json.loads(kv["rule"])): s["rules"][kv["share_name"]] = json.loads(kv["rule"])
elif m == "load":
    R["data"] = {"rule": [{k: v for k, v in r.items() if k != st.get("drop_key")} for r in s["rules"].get(kv["share_name"], [])]}
elif api == "SYNO.Core.Share.Permission" and m == "set":
    s.setdefault("perm", {})[kv["user_group_type"]] = json.loads(kv["permissions"])
elif api == "SYNO.Core.Share.Permission" and m == "list":
    ty = kv["user_group_type"]; given = {x["name"]: x for x in s.get("perm", {}).get(ty, [])}
    names = ["administrators", "users"] if ty == "local_group" else ["sheijden", "admin", "plex"]
    R["data"] = {"items": [{"name": n, "is_writable": given.get(n, {}).get("is_writable", n == "administrators" and ty not in s.get("perm", {})),
                            "is_readonly": n == st.get("extra_reader"), "is_deny": False} for n in names]}
elif m == "set_schedule": s["sched"] = True
elif m == "get_schedule": R["data"] = {"enable_snapshot_schedule": s.get("sched", False), "schedule": {"hour": 4, "min": 55}}
elif api == "SYNO.DisasterRecovery.Retention" and m == "set": s["ret"] = True
elif api == "SYNO.DisasterRecovery.Retention" and m == "get":
    R["data"] = {"policyType": 128, "advPolicyType": 12, "advDaily": 14, "advWeekly": 8} if s.get("ret") else {}
elif m == "create": s["snaps"].append({"time": "GMT+01-2026.12.21-12.00.00", "worm_lock": False, "desc": json.loads(kv["snapinfo"])["desc"]})
elif m == "list":
    i = st.get("snap_calls", 0); st["snap_calls"] = i + 1
    seq = st.get("snaps_seq")
    R["data"] = {"snapshots": seq[min(i, len(seq) - 1)] if seq else s["snaps"]}
elif m == "delete":
    gone = json.loads(kv["snapshots"]); s["snaps"] = [x for x in s["snaps"] if x["time"] not in gone]
    st["deleted_snaps"] = gone
save(); out(R)
'''


def run(state, *args):
    with tempfile.TemporaryDirectory() as d:
        return run_in(d, state, *args)


def run_in(d, state, *args):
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
bad = [u for u in used if re.search(r"\.(User|Group|Firewall|TaskScheduler|Package|Security|ACL)\b", u)]
check("no user/group/ACL/firewall/task/package API anywhere in the script", not bad)
# Share.Permission is allowed on purpose since 2026-12-21 (share-level rw only, never users or groups); it must stay the only one
check("only SYNO.Core.Share.Permission of the permission family is used", {u for u in used if "Permission" in u} == {"SYNO.Core.Share.Permission"})

rc, out, st = run(base(), "--preflight")
writes = [x for x in st["log"] if x[0] == "call" and x[3] in ("create", "save", "set_schedule", "set", "delete")]
check("preflight: rc 0 and no write call", rc == 0 and not writes)

rc, out, st = run(base(free=20), "--preflight")
check("preflight: refuses below 25 % free", rc == 1)


def wr(st, *m):
    return [x for x in st["log"] if x[0] == "call" and x[3] in m]


OWN = "nas-family-photos-plan: made by this script, unlocked"
rc, out, st = run(base(), "--share", "fp-canary", "--execute")
check("execute: 7 steps ok with read-back, share exists, rule per node",
      rc == 0 and out.count("(read back)") == 7 and "fp-canary" in st["share"]["shares"] and len(st["share"]["rules"]["fp-canary"]) == 3
      and all(r["root_squash"] == "all_admin" and r["async"] is False for r in st["share"]["rules"]["fp-canary"])
      and "other shares unchanged" in out)

s2 = base(); s2["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s2, "--share", "fp-canary", "--execute")
check("execute on an existing share is refused, nothing written", rc == 1 and "REFUSED" in out
      and not wr(st, "create", "save"))

rc, out, st = run(base(fail_at="save"), "--share", "fp-canary", "--execute")
check("a failing step stops the run, later steps not attempted",
      rc != 0 and "STOP step nfs-rule" in out and not [x for x in st["log"] if len(x) > 3 and x[3] in ("set_schedule", "set")])

s3 = base(); s3["share"]["shares"]["fp-canary"] = 0; s3["share"]["snaps"] = [{"time": "t", "worm_lock": False, "desc": OWN}]
rc, out, st = run(s3, "--share", "fp-canary", "--rollback", "--execute")
check("rollback removes an empty share and its own snapshot", rc == 0 and "fp-canary" not in st["share"]["shares"] and st["deleted_snaps"] == ["t"])

s4 = base(); s4["share"]["shares"]["fp-canary"] = 1024
rc, out, st = run(s4, "--share", "fp-canary", "--rollback", "--execute")
check("rollback refuses a share that holds data", rc == 1 and "fp-canary" in st["share"]["shares"])

rc, out, st = run(base(login_ok=False), "--preflight")
check("login failure (code 400): exit 2 after ONE attempt, no retry", rc == 2 and st["logins"] == 1)
rc, out, st = run(base(login_ok=False, login_code=404), "--preflight")
check("login failure (TOTP reuse 404): exit 2 after exactly 2 attempts", rc == 2 and st["logins"] == 2)
rc, out, st = run(base(), "--share", "Bad_Name")
check("bad share name refused", rc == 2)

# 1. name allow-list
s = base(); s["share"]["shares"]["data"] = 0
for extra in (["--rollback", "--execute"], ["--execute"], ["--preflight"]):
    rc, out, st = run(s, "--share", "data", *extra)
    check(f"name outside the allow-list refused ({' '.join(extra)}), no DSM contact", rc == 2 and "data" in st["share"]["shares"] and not st.get("log"))

# 2. not measured = refuse
s = base(no_usage_field=True); s["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("missing usage field: refused, share kept", rc == 1 and "not measured" in out and "fp-canary" in st["share"]["shares"] and not wr(st, "delete"))
s = base(fail_list="SYNO.Core.Share.Snapshot"); s["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("failed snapshot list: refused, share kept", rc == 1 and "not measured" in out and "fp-canary" in st["share"]["shares"] and not wr(st, "delete"))
s = base(fail_list="SYNO.Core.Share"); s["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("failed share list on rollback: non-zero, not reported as absent", rc != 0 and "absent" not in out and not wr(st, "delete"))
rc, out, st = run(s, "--share", "fp-canary", "--preflight")
check("failed share list on preflight: non-zero", rc == 1 and "not measured" in out)

# 3. only own snapshots, recheck
s = base(); s["share"]["shares"]["fp-canary"] = 0
s["share"]["snaps"] = [{"time": "own", "worm_lock": False, "desc": OWN}, {"time": "sched", "worm_lock": False, "desc": "schedule"}]
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("rollback refuses when snapshots not made by the script exist, deletes nothing",
      rc == 1 and "not made by this script" in out and not wr(st, "delete") and len(st["share"]["snaps"]) == 2)
s = base(usage_seq=[0, 5]); s["share"]["shares"]["fp-canary"] = 0
s["share"]["snaps"] = [{"time": "own", "worm_lock": False, "desc": OWN}]
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("usage rises between first read and the delete: recheck refuses, nothing deleted",
      rc == 1 and "RECHECK" in out and not wr(st, "delete", "save") and "fp-canary" in st["share"]["shares"])
own = [{"time": "own", "worm_lock": False, "desc": OWN}]
s = base(snaps_seq=[own, own, own + [{"time": "late", "worm_lock": False, "desc": "schedule"}]]); s["share"]["shares"]["fp-canary"] = 0
s["share"]["snaps"] = list(own)
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("a foreign snapshot appears right before the share delete: refused, share kept",
      rc == 1 and "RECHECK" in out and "fp-canary" in st["share"]["shares"] and not [x for x in st["log"] if x[:2] == ["call", "SYNO.Core.Share"] and x[3] == "delete"])

# 5. preflight + execute
rc, out, st = run(base(), "--preflight", "--execute")
check("--preflight with --execute refused before any DSM contact", rc == 2 and not st.get("log"))

# 6. other shares compared
rc, out, st = run(base(tamper="create"), "--share", "fp-canary", "--execute")
check("another share changes during create: loud stop rc 3", rc == 3 and "LOUD STOP" in out)
s = base(tamper="delete"); s["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("another share changes during delete: loud stop rc 3", rc == 3 and "LOUD STOP" in out)
rc, out, st = run(base(fail_at="load"), "--share", "fp-canary", "--execute")
check("other shares not readable before create: nothing written", rc == 1 and not wr(st, "create"))

# review round 2 (Argus)
OWNS = [{"time": "own", "worm_lock": False, "desc": OWN}]
for val in (float("nan"), -1, float("inf")):
    s = base(); s["share"]["shares"]["fp-canary"] = val
    rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
    check(f"usage {val} is not empty: refused, share kept", rc == 1 and "fp-canary" in st["share"]["shares"] and not wr(st, "delete", "save"))

# simplification: family-photos can never be removed by the script
s = base(); s["share"]["shares"]["family-photos"] = 0
s["share"]["rules"] = {"family-photos": [{"client": "x", "privilege": "rw", "root_squash": "all_admin", "async": False}]}
for extra in (["--rollback", "--execute"], ["--rollback"], ["--rollback", "--execute", "--preflight"]):
    rc, out, st = run(s, *extra)
    check(f"family-photos {' '.join(extra)}: zero DSM calls, refused, share kept",
          rc == 2 and "REFUSED" in out and not st.get("log") and "family-photos" in st["share"]["shares"])
check("script has no ls-proof code left", "mount-ls-proof" not in src and "proof_ok" not in src)
for val in ("1e-400", "0", "0.0", False, True, None, [], {}, ""):
    s = base(); s["share"]["shares"]["fp-canary"] = val
    rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
    check(f"usage {val!r} (bool, text, null, container) is not empty: refused, share kept, no write",
          rc == 1 and "fp-canary" in st["share"]["shares"] and not wr(st, "delete", "save") and "Traceback" not in out)
for val in (0, 0.0, -0.0):
    s = base(); s["share"]["shares"]["fp-canary"] = val
    rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
    check(f"usage {val!r} real number zero: share removed", rc == 0 and "fp-canary" not in st["share"]["shares"])

s = base(usage_seq=[0, 0, 5]); s["share"]["shares"]["fp-canary"] = 0
s["share"]["rules"] = {"fp-canary": []}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("use appears after the NFS rules are gone: share kept, old (empty) list put back",
      rc == 1 and "put back exactly" in out and "fp-canary" in st["share"]["shares"] and st["share"]["rules"]["fp-canary"] == []
      and not [x for x in st["log"] if x[:2] == ["call", "SYNO.Core.Share"] and x[3] == "delete"])
rc, out, st = run(base(), "--rollback", "--share", "fp-canary")
check("dry-run --rollback shows the way back, not the create plan", rc == 0 and "would delete the share" in out and "would create-share" not in out and not st.get("log"))

rc, out, st = run(base(no_volume=True), "--preflight")
check("no volume: neat refusal, no traceback", rc == 1 and "not measured" in out and "Traceback" not in out)
rc, out, st = run(base(total=0), "--preflight")
check("total 0: neat refusal, no traceback", rc == 1 and "not measured" in out and "Traceback" not in out)
rc, out, st = run(base(), "--prefl")
check("abbreviated option refused", rc == 2)

rc, out, st = run(base(drop_key="root_squash"), "--share", "fp-canary", "--execute")
check("read-back with a missing key: neat stop with way back, no traceback",
      rc == 1 and "Traceback" not in out and "--rollback --execute" in out and "STOP step nfs-rule" in out)

# restore of the exact old list (try/finally)
ORIG = [{"client": "10.9.9.9", "privilege": "ro", "root_squash": "root_squash", "async": True}]
s = base(usage_seq=[0, 0, 5]); s["share"]["shares"]["fp-canary"] = 0; s["share"]["rules"] = {"fp-canary": list(ORIG)}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("use after rule removal: exactly the OLD list is back (not the plan list), share kept",
      rc == 1 and st["share"]["rules"]["fp-canary"] == ORIG and "fp-canary" in st["share"]["shares"] and "put back exactly" in out)
s = base(usage_seq=[0, 0, 5]); s["share"]["shares"]["fp-canary"] = 0; s["share"]["rules"] = {"fp-canary": []}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("old list was empty: empty list restored, not the plan list", rc == 1 and st["share"]["rules"]["fp-canary"] == [])
s = base(snaps_seq=[[], [], ["x"]]); s["share"]["shares"]["fp-canary"] = 0; s["share"]["rules"] = {"fp-canary": list(ORIG)}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("garbage snapshot reply after rule removal: no traceback, old list back, share kept",
      rc == 1 and "Traceback" not in out and st["share"]["rules"]["fp-canary"] == ORIG and "fp-canary" in st["share"]["shares"])
s = base(snaps_seq=[["x"]]); s["share"]["shares"]["fp-canary"] = 0
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("garbage snapshot reply at the start: neat refusal, no traceback", rc == 1 and "not measured" in out and "Traceback" not in out)
s = base(usage_seq=[0, 0, 5], nosave=True); s["share"]["shares"]["fp-canary"] = 0; s["share"]["rules"] = {"fp-canary": list(ORIG)}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("restore read-back differs: manual restore steps printed", rc == 1 and "NOT CONFIRMED BACK" in out and "restore by hand" in out)
s = base(fail_at="delete"); s["share"]["shares"]["fp-canary"] = 0; s["share"]["rules"] = {"fp-canary": list(ORIG)}
rc, out, st = run(s, "--share", "fp-canary", "--rollback", "--execute")
check("share delete fails: old rules back", rc == 1 and st["share"]["rules"]["fp-canary"] == ORIG)
# tsk-2026-09-26-005: family shares gezin-test (canary) and gezin (real), NFS read-only, same latches
rc, out, st = run(base(), "--share", "gezin-test", "--execute")
check("gezin-test canary: 7 steps read back, NFS ro for 3 nodes, other shares unchanged",
      rc == 0 and out.count("(read back)") == 7 and "gezin-test" in st["share"]["shares"]
      and len(st["share"]["rules"]["gezin-test"]) == 3
      and all(r["privilege"] == "ro" and r["root_squash"] == "all_admin" for r in st["share"]["rules"]["gezin-test"])
      and "other shares unchanged" in out)
rc, out, st = run(base(), "--share", "gezin", "--execute")
check("gezin real share: created ro", rc == 0 and all(r["privilege"] == "ro" for r in st["share"]["rules"]["gezin"]))
check("gezin keeps both writers",
      {p["name"] for p in st["share"]["perm"]["local_user"] if p["is_writable"]} == {"sheijden", "admin"})
personal = ("gezin-profiel-1", "gezin-profiel-2", "gezin-profiel-3")
for sh in personal:
    rc, out, st = run(base(), "--share", sh, "--execute")
    share = st["share"]
    check(f"{sh} created with description, NFS ro on all nodes and only admin granted access",
          rc == 0 and out.count("(read back)") == 7 and share["desc"] and len(share["rules"][sh]) == 3
          and all(r["privilege"] == "ro" and r["root_squash"] == "all_admin" for r in share["rules"][sh])
          and share["perm"]["local_user"] == [{"name": "admin", "is_writable": True, "is_readonly": False, "is_deny": False}])
    rc, out, st = run(base(), "--share", sh, "--canary-nfs", "rw", "--execute")
    check(f"{sh} cannot open NFS writing, zero DSM calls", rc == 2 and not st.get("log"))
rc, out, st = run(base(extra_reader="sheijden"), "--share", personal[0], "--execute")
check("personal share read-back refuses an extra reader before the snapshot",
      rc == 1 and "STOP step perm-user" in out and not st["share"]["snaps"])
rc, out, st = run(base(), "--share", "fp-canary", "--execute")
check("fp-canary still rw", rc == 0 and all(r["privilege"] == "rw" for r in st["share"]["rules"]["fp-canary"]))
s = base(); s["share"]["shares"]["gezin-test"] = 0
rc, out, st = run(s, "--share", "gezin-test", "--rollback", "--execute")
check("gezin-test rollback removes the empty canary", rc == 0 and "gezin-test" not in st["share"]["shares"])
s = base(); s["share"]["shares"]["gezin-test"] = 1024
rc, out, st = run(s, "--share", "gezin-test", "--rollback", "--execute")
check("gezin-test rollback refuses a share with data", rc == 1 and "gezin-test" in st["share"]["shares"] and not wr(st, "delete"))
# --canary-nfs: open gezin-test for the test file and close it again; nothing else can be opened
rc, out, st = run(base(), "--share", "gezin-test", "--execute")
privs = lambda st: {x["privilege"] for x in st["share"]["rules"]["gezin-test"]}
s = base(); s["share"] = st["share"]
rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "rw", "--execute")
check("canary-nfs rw: rule opened, read back, other shares unchanged", rc == 0 and "OPEN until" in out and privs(st) == {"rw"} and "other shares unchanged" in out)
s = base(); s["share"] = st["share"]
rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "ro", "--execute")
check("canary-nfs ro: rule closed again", rc == 0 and privs(st) == {"ro"} and len(st["share"]["rules"]["gezin-test"]) == 3)
s = base(); s["share"] = st["share"]; s["nosave"] = True
rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "rw", "--execute")
check("canary-nfs: a save that does not stick is a STOP and says it may be open", rc == 1 and "STOP" in out and "may still be WRITABLE" in out)
import copy
opened = copy.deepcopy(st["share"])
for x in opened["rules"]["gezin-test"][:2]: x["privilege"] = "rw"
s = base(); s["share"] = copy.deepcopy(opened)
rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "ro", "--execute")
check("canary-nfs ro: a half-open rule list is closed too", rc == 0 and privs(st) == {"ro"} and "closed" in out)
for name, kw in (("failed login", {"login_ok": False}), ("failed load", {"fail_at": "load"}), ("failed save", {"fail_at": "save"})):
    s = base(); s["share"] = copy.deepcopy(opened); s.update(kw)
    rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "ro", "--execute")
    check(f"canary-nfs ro: {name} says the share may still be writable", rc != 0 and "may still be WRITABLE" in out)
s = base(); s["share"] = copy.deepcopy(opened)
for x in s["share"]["rules"]["gezin-test"]: x["privilege"] = "ro"
st = s
s = base(); s["share"] = st["share"]; s["share"]["rules"]["gezin-test"][0]["client"] = "172.16.0.0/20"
rc, out, st = run(s, "--share", "gezin-test", "--canary-nfs", "rw", "--execute")
check("canary-nfs: a rule made by hand is left alone", rc == 1 and "REFUSED" in out and not wr(st, "save"))
rc, out, st = run(base(), "--share", "gezin-test", "--canary-nfs", "rw", "--execute")
check("canary-nfs: absent share refused", rc == 1 and not wr(st, "save"))
rc, out, st = run(base(), "--share", "gezin-test", "--canary-nfs", "rw")
check("canary-nfs without --execute sends nothing", rc == 0 and not st.get("log"))
for extra in (("--share", "gezin"), ("--share", "family-photos"), ("--share", "fp-canary"), ("--share", "gezin-test", "--rollback")):
    rc, out, st = run(base(), *extra, "--canary-nfs", "rw", "--execute")
    check(f"canary-nfs refused for {' '.join(extra)}, zero DSM calls", rc == 2 and not st.get("log"))
for sh in ("gezin", "family-photos", *personal):
    s = base(); s["share"]["shares"][sh] = 0
    rc, out, st = run(s, "--share", sh, "--rollback", "--execute")
    check(f"{sh} can never be removed: zero DSM calls", rc == 2 and "REFUSED" in out and not st.get("log") and sh in st["share"]["shares"])
for bad in ("gezin-persoon", "DATA", "gezin-test/../DATA"):
    rc, out, st = run(base(), "--share", bad, "--execute")
    check(f"share name {bad} refused, zero DSM calls", rc == 2 and not st.get("log"))
print("all ok")
