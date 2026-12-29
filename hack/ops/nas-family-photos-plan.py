#!/usr/bin/env python3
"""tsk-2026-09-26-005 / tsk-2026-09-15-017 - change plan for the NAS share `family-photos` (Immich originals).

NOT EXECUTED YET. Dry-run is the default and touches nothing, not even DSM. Writes need `--execute`.

What it plans (one share, exactly these DSM API calls, in this order):
  1 SYNO.Core.Share 1 create            the share on /volume1 (Btrfs, no recycle bin, no quota)
  2 SYNO.Core.FileServ.NFS.SharePrivilege 1 save   NFS rule per node IP, ro for gezin shares, otherwise rw, squash all_admin, sync
  3 SYNO.Core.Share.Snapshot 1 set_schedule        daily 04:55, same as the other shares
  4 SYNO.DisasterRecovery.Retention 1 set           14 daily + 8 weekly (policyType 128, advPolicyType 12)
  5-6 SYNO.Core.Share.Permission 1 set              group and user permissions for this share
  7 SYNO.Core.Share.Snapshot 1 create               one manual snapshot, NOT locked (so the canary can be undone)
Each step has a read-back; the first failing step stops the run (nothing later is attempted) and is reported.
`--rollback --execute` exists only for fp-canary and gezin-test. For every other share `--rollback` is refused
before any contact with the NAS: an empty share left standing is harmless; removing it is done by hand in DSM after
someone has looked. The canary rollback refuses a share that holds data, any snapshot it did not make itself, and
anything it could not measure; it keeps the old NFS rule list and puts exactly that list back on any failure after the
removal (try/finally), reads it back and prints the manual restore steps if it differs. Only names in WRITE_SHARES
are writable. Every write run reads all other shares with their NFS rules before and after and stops loudly on a difference.

Hard limits (this morning a group change locked the team out of DSM): the script can only call the APIs in ALLOWED.
No user, group, ACL, firewall, task-scheduler or package API is reachable; test-nas-family-photos-plan.py asserts that.
Login goes through chg-2026-10-21-001-dsm.sh (password/OTP/sid never printed): any login error stops at once; only a reused TOTP code (404)
waits one window and tries once more (2 attempts at most), then exit 2. --preflight with --execute is refused.

Squash choice: `all_admin` maps every client uid to DSM admin, so the pod uid is irrelevant on the server and the
placeholder uid 1500 in the Immich helmrelease needs no matching DSM user (no user creation = no lockout class of risk).
Derived from DSM's NFS options and the existing MULTIMEDIA rule; the effective uid on the NAS is admin (uid not read).
`async=false` (sync) because photos are irreplaceable; the other rules use async.

Verified shapes: step 2 (evidence ops/evidence/chg-2026-11-26-004). UNVERIFIED shapes: steps 1, 3, 4, 5 (taken from the
DSM web UI and the nas-snapshots runbook). That is why the first run is the canary: `--share fp-canary --execute`, read
back, `--rollback --execute`, and only then the real share name.

usage:
  nas-family-photos-plan.py                              # dry-run: print the plan, no DSM contact
  nas-family-photos-plan.py --preflight                  # login + read-only checks (free space, share absent, NFS global)
  nas-family-photos-plan.py --share fp-canary --execute  # canary
  nas-family-photos-plan.py --share fp-canary --rollback --execute
  nas-family-photos-plan.py --share gezin-test --canary-nfs rw|ro --execute   # open and close NFS writing, canary only
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DSM = os.environ.get("NAS_FP_DSM") or os.path.join(HERE, "chg-2026-10-21-001-dsm.sh")  # override: tests only
NODES = ["172.16.2.81", "172.16.2.82", "172.16.2.83"]  # Talos workers, same as the minio and cluster rules
MIN_FREE_PCT = 25.0  # nas-capacity-rules warns at 20 %
CANARIES = {"fp-canary", "gezin-test"}  # the only shares --rollback may remove (empty, own snapshots only)
PERSONAL_SHARES = {"gezin-profiel-1", "gezin-profiel-2", "gezin-profiel-3"}
WRITE_SHARES = CANARIES | {"family-photos", "gezin"} | PERSONAL_SHARES
# tsk-2026-09-26-005 family shares (design 2026-12-20): NFS is read-only for the nodes (the sync job only reads);
# people write over SMB, which needs DSM users and is NOT reachable from this script (see ALLOWED).
RO_SHARES = {"gezin-test", "gezin"} | PERSONAL_SHARES
DESC = {"family-photos": "Immich originals (family photos)", "fp-canary": "Immich originals (family photos)",
        "gezin-test": "Family share canary (sync job test)", "gezin": "Shared family folder",
        **{share: f"Personal folder ({share})" for share in PERSONAL_SHARES}}
SNAP_DESC = "nas-family-photos-plan: made by this script, unlocked"  # rollback deletes only snapshots with this desc
TOTP_REUSE_CODE = "404"
NFS_FLAVOR = {"kerberos": False, "kerberos_integrity": False, "kerberos_privacy": False, "sys": True}
ALLOWED = {  # (api, method); everything else is refused before it is sent
    ("SYNO.Core.Storage.Volume", "list"), ("SYNO.Core.FileServ.NFS", "get"), ("SYNO.Core.Share", "list"),
    ("SYNO.Core.Share", "create"), ("SYNO.Core.Share", "delete"),
    ("SYNO.Core.FileServ.NFS.SharePrivilege", "load"), ("SYNO.Core.FileServ.NFS.SharePrivilege", "save"),
    ("SYNO.Core.Share.Snapshot", "get_schedule"), ("SYNO.Core.Share.Snapshot", "set_schedule"),
    ("SYNO.Core.Share.Snapshot", "list"), ("SYNO.Core.Share.Snapshot", "create"), ("SYNO.Core.Share.Snapshot", "delete"),
    ("SYNO.DisasterRecovery.Retention", "get"), ("SYNO.DisasterRecovery.Retention", "set"),
    ("SYNO.Core.Share.Permission", "list"), ("SYNO.Core.Share.Permission", "set"),
}


def j(x):
    return json.dumps(x, separators=(",", ":"))


def priv(share):
    return "ro" if share in RO_SHARES else "rw"


def nfs_rules(share="family-photos"):
    return [{"async": False, "client": ip, "crossmnt": False, "insecure": True, "privilege": priv(share),
             "root_squash": "all_admin", "security_flavor": NFS_FLAVOR} for ip in NODES]


def perm_users(share):
    # NFS all_admin needs admin. Add the owner of a personal folder by hand in DSM.
    return ("admin",) if share in PERSONAL_SHARES else ("sheijden", "admin")


# Shape proven on fp-canary 2026-12-21: a new share has task_id -1 and DSM wants the full schedule object
# (a short one, without task_id and date, gave code 403).
SCHEDULE = {"date": time.strftime("%Y/%m/%d"), "date_type": 0, "hour": 4, "last_work_hour": 4, "min": 55,
            "monthly_week": [], "repeat": 0, "repeat_hour": 0, "repeat_min": 0, "week_name": "0,1,2,3,4,5,6"}


def steps(share):
    """(name, api, version, method, args, readback_fn_name, undo or None)."""
    return [
        ("create-share", "SYNO.Core.Share", "1", "create",
         [f"name={share}", "shareinfo=" + j({"name": share, "vol_path": "/volume1", "desc": DESC[share],
                                              "enable_recycle_bin": False, "enable_share_cow": True,
                                              "enable_share_compress": False, "share_quota": 0, "hidden": False})]),
        ("nfs-rule", "SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save",
         [f"share_name={share}", "rule=" + j(nfs_rules(share))]),
        ("snapshot-schedule", "SYNO.Core.Share.Snapshot", "1", "set_schedule",
         [f"name={share}", "task_id=-1", "enable_snapshot_schedule=true", "schedule=" + j(SCHEDULE)]),
        # the short form (4 adv fields) gave code 1001; DSM wants all adv fields, as get returns them
        ("retention", "SYNO.DisasterRecovery.Retention", "1", "set",
         [f"name={share}", "type=Share", "policyType=128", "advPolicyType=12", "advHourly=0", "advMinimum=0",
          "advDaily=14", "advWeekly=8", "advMonthly=0", "advYearly=0", "advRetainDay=1"]),
        # Share permissions touch neither users nor groups: the administrators group (plex, homeassistant, atlas-ops
        # are members) loses its default rw on this share. Grant rw individually below.
        ("perm-group", "SYNO.Core.Share.Permission", "1", "set",
         [f"name={share}", "user_group_type=local_group",
          "permissions=" + j([{"name": "administrators", "is_readonly": False, "is_writable": False, "is_deny": False}])]),
        ("perm-user", "SYNO.Core.Share.Permission", "1", "set",
         [f"name={share}", "user_group_type=local_user",
          "permissions=" + j([{"name": n, "is_readonly": False, "is_writable": True, "is_deny": False}
                              for n in perm_users(share)])]),
        ("manual-snapshot", "SYNO.Core.Share.Snapshot", "1", "create",
         [f"name={share}", "snapinfo=" + j({"desc": SNAP_DESC, "lock": False})]),
    ]


def _dsm(*args):
    if len(args) >= 3 and args[0] == "call" and (args[1], args[3] if len(args) > 3 else "") not in ALLOWED:
        return {"success": False, "error": f"refused: {args[1:4]} is not in ALLOWED"}
    try:
        p = subprocess.run([DSM, *args], capture_output=True, text=True, timeout=180)
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception as e:  # noqa: BLE001
        return {"success": False, "error": f"dsm.sh {type(e).__name__}"}
    return r if isinstance(r, dict) else {"success": False, "error": "reply is not an object"}


def login():
    """Any login error stops the run at once. Only a reused TOTP code (DSM answers 404) may wait one window and
    try once more. Maximum two attempts in total."""
    for i in range(2):
        r = _dsm("login")
        if r.get("login") == "success":
            return True
        print(f"login attempt {i + 1} failed code={r.get('code')}")
        if i == 0 and str(r.get("code")) == TOTP_REUSE_CODE:
            time.sleep(float(os.environ.get("NAS_FP_RETRY_S", "31")))
            continue
        return False
    return False


def call(api, ver, method, *kv):
    return _dsm("call", api, ver, method, *kv)


def data(r):
    return r.get("data") if r.get("success") and isinstance(r.get("data"), dict) else None


def list_shares(*extra):
    """{name: share dict} or None when the list could not be measured."""
    d = data(call("SYNO.Core.Share", "1", "list", "offset=0", "limit=-1", *extra))
    if d is None or not isinstance(d.get("shares"), list):
        return None
    try:
        return {s["name"]: s for s in d["shares"]}
    except (KeyError, TypeError):
        return None


def list_snapshots(share):
    """Snapshot list or None when it could not be measured."""
    d = data(call("SYNO.Core.Share.Snapshot", "2", "list", f"name={share}", "offset=0", "limit=-1",
                  'additional=["desc","worm_lock"]'))
    if d is None or not isinstance(d.get("snapshots"), list) or not all(isinstance(x, dict) for x in d["snapshots"]):
        return None
    return d["snapshots"]


def other_shares(share):
    """Every other share with its NFS rules, for the before/after comparison. None when anything is not measured."""
    names = list_shares()
    if names is None:
        return None
    out = {}
    for n in sorted(names):
        if n == share:
            continue
        d = data(call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "load", f"share_name={n}"))
        if d is None:
            return None
        out[n] = j(sorted(j(r) for r in (d.get("rule") or [])))
    return out


def preflight(share):
    """Read-only. Returns (ok, lines)."""
    out, ok = [], True
    vol = data(call("SYNO.Core.Storage.Volume", "1", "list", "offset=0", "limit=-1", "location=internal"))
    vols = [x for x in ((vol or {}).get("volumes") or []) if isinstance(x, dict) and x.get("display_name") == "Volume 1"]
    try:
        v = vols[0]
        total = int(v["size_total_byte"])
        free = 100.0 * int(v["size_free_byte"]) / total
    except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError):
        return False, ["FAIL volume 1 free space not measured (volume missing, total 0 or fields unreadable)"]
    out.append(f"volume {v.get('display_name')} status={v.get('status')} free={free:.1f}% (min {MIN_FREE_PCT}%)")
    ok &= v.get("status") == "normal" and free >= MIN_FREE_PCT
    nfs = data(call("SYNO.Core.FileServ.NFS", "1", "get")) or {}
    out.append(f"nfs enabled={nfs.get('enable_nfs')} v4={nfs.get('enable_nfs_v4')} minor={nfs.get('enabled_minor_ver')}")
    ok &= bool(nfs.get("enable_nfs"))
    shares = list_shares()
    if shares is None:
        out.append("FAIL share list not measured")
        return False, out
    out.append(f"shares={len(shares)} {share} exists={share in shares}")
    return ok, out


def nfs_ok(share, want):
    """True when the share has exactly our rule per node with this privilege."""
    return sorted((x["client"], x["privilege"], x["root_squash"], bool(x["async"])) for x in (nfs_load(share) or [])) == \
        sorted((ip, want, "all_admin", False) for ip in NODES)


def readback(share, name):
    if name == "create-share":
        return share in (list_shares() or {})
    if name == "nfs-rule":
        return nfs_ok(share, priv(share))
    if name == "snapshot-schedule":
        d = data(call("SYNO.Core.Share.Snapshot", "1", "get_schedule", f"name={share}")) or {}
        s = d.get("schedule") or {}
        return bool(d.get("enable_snapshot_schedule")) and (s.get("hour"), s.get("min")) == (4, 55)
    if name == "retention":
        d = data(call("SYNO.DisasterRecovery.Retention", "1", "get", "type=Share", f"name={share}")) or {}
        return (d.get("policyType"), d.get("advPolicyType"), d.get("advDaily"), d.get("advWeekly")) == (128, 12, 14, 8)
    if name in ("perm-group", "perm-user"):
        t = "local_group" if name == "perm-group" else "local_user"
        d = data(call("SYNO.Core.Share.Permission", "1", "list", f"name={share}", f"user_group_type={t}", "offset=0", "limit=-1")) or {}
        got = sorted(i["name"] for i in d["items"] if i.get("is_writable") or i.get("is_readonly") or i.get("is_deny"))
        expected = () if name == "perm-group" else perm_users(share)
        return got == sorted(expected) and all(i["is_writable"] for i in d["items"] if i["name"] in expected)
    if name == "manual-snapshot":
        return any(s.get("desc") == SNAP_DESC for s in (list_snapshots(share) or []))
    return False


def execute(share):
    for name, api, ver, method, args in steps(share):
        r = call(api, ver, method, *args)
        if not r.get("success"):
            print(f"STOP step {name}: {r.get('error')}; later steps NOT attempted; run --rollback to undo")
            return 1
        try:
            good = readback(share, name)
        except (KeyError, TypeError, ValueError, AttributeError):
            good = None
        if not good:
            why = "read-back reply unreadable (missing key)" if good is None else "read-back differs"
            print(f"STOP step {name}: write ok but {why}; later steps NOT attempted; "
                  f"way back: run --share {share} --rollback --execute (it refuses if data or foreign snapshots exist)")
            return 1
        print(f"ok {name} (read back)")
    return 0


STILL_OPEN = ("ATTENTION: gezin-test may still be WRITABLE over NFS. Try --canary-nfs ro again; if that fails, close it by hand "
              "in DSM: Control Panel, Shared Folder, gezin-test, NFS Permissions.")


def canary_nfs(share, want):
    """tsk-2026-09-26-005: open gezin-test for writing over NFS so a job can put the test file there, and close it again.
    Only our own rules (one per node, any mix of ro and rw) are replaced: anything else means someone changed them by hand,
    then nothing is sent."""
    try:
        have = sorted((x["client"], x["privilege"] in ("ro", "rw"), x["root_squash"], bool(x["async"])) for x in (nfs_load(share) or []))
    except (KeyError, TypeError):
        have = None
    if have != sorted((ip, True, "all_admin", False) for ip in NODES):
        print("REFUSED: the NFS rules of the share are not the script's own (or not measured); nothing changed")
        return 1
    rules = [dict(x, privilege=want) for x in nfs_rules(share)]
    r = call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save", f"share_name={share}", "rule=" + j(rules))
    try:
        good = bool(r.get("success")) and nfs_ok(share, want)
    except (KeyError, TypeError):
        good = False
    if not good:
        print(f"STOP: nfs rule {want} not confirmed")
        return 1
    print("nfs rule rw (read back): OPEN until --canary-nfs ro" if want == "rw" else "nfs rule ro (read back): closed")
    return 0


def rollback_state(share):
    """(problem or None, snapshots to delete). A problem is a reason to refuse; 'absent' is reported as problem 'ABSENT'."""
    shares = list_shares('additional=["share_quota"]')
    if shares is None:
        return "REFUSED: share list not measured", []
    if share not in shares:
        return "ABSENT", []
    used = shares[share].get("share_quota_used") if isinstance(shares[share], dict) else None
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return "REFUSED: share usage not measured (field missing or not a number)", []
    if not (math.isfinite(used) and used == 0):
        return "REFUSED: the share holds data or its usage is not exactly 0; rollback never deletes data", []
    sn = list_snapshots(share)
    if sn is None:
        return "REFUSED: snapshot list not measured", []
    if any(s.get("worm_lock") for s in sn):
        return "REFUSED: a locked snapshot exists; it expires by itself, then run the rollback again", []
    foreign = [s for s in sn if s.get("desc") != SNAP_DESC]
    if foreign:
        return f"REFUSED: {len(foreign)} snapshot(s) not made by this script exist (scheduled or manual); rollback never deletes them", []
    return None, sn


def nfs_load(share):
    """The NFS rule list of a share as DSM returns it, or None when not measured."""
    d = data(call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "load", f"share_name={share}"))
    if d is None or not isinstance(d.get("rule"), list):
        return None
    return d["rule"]


def same_rules(a, b):
    return j(sorted(j(r) for r in a)) == j(sorted(j(r) for r in b))


def restore_rules(share, orig):
    """Put exactly the old list back, read it back, print the manual steps when it differs."""
    r = call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save", f"share_name={share}", "rule=" + j(orig))
    now = nfs_load(share)
    if r.get("success") and now is not None and same_rules(now, orig):
        print("NFS rules put back exactly as they were (read back equal)")
        return True
    print(f"NFS RULES NOT CONFIRMED BACK: restore by hand in DSM: Control Panel, Shared Folder, {share}, NFS Permissions; "
          f"there were {len(orig)} rule(s) before the rollback started. The share itself was not deleted.")
    return False


def rollback(share):
    if share not in CANARIES:
        print("REFUSED: rollback exists for the canaries only")
        return 2
    problem, sn = rollback_state(share)
    if problem == "ABSENT":
        print("share absent: nothing to undo")
        return 0
    if problem:
        print(problem)
        return 1
    problem, sn = rollback_state(share)  # re-read immediately before the first delete
    if problem:
        print(f"RECHECK {problem}")
        return 1
    orig = nfs_load(share)
    if orig is None:
        print("REFUSED: the NFS rules of the share were not measured; nothing changed")
        return 1
    removal_sent = False
    deleted = False
    try:
        if sn:
            r = call("SYNO.Core.Share.Snapshot", "1", "delete", f"name={share}", "snapshots=" + j([s["time"] for s in sn]))
            print(f"delete own snapshots success={r.get('success')}")
            if not r.get("success"):
                return 1
        removal_sent = True
        r = call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save", f"share_name={share}", "rule=[]")
        print(f"nfs rules removed success={r.get('success')}")
        if not r.get("success"):
            return 1
        problem, sn = rollback_state(share)  # last check comes AFTER the clients lost access, right before the delete
        if problem or sn:
            print(f"RECHECK {problem or 'snapshots reappeared'}; share NOT deleted")
            return 1
        r = call("SYNO.Core.Share", "1", "delete", "name=" + j([share]))
        print(f"share deleted success={r.get('success')}")
        deleted = bool(r.get("success"))
        return 0 if deleted else 1
    except Exception as e:  # noqa: BLE001
        print(f"ERROR during rollback ({type(e).__name__}); share NOT confirmed deleted")
        return 1
    finally:
        if removal_sent and not deleted:
            restore_rules(share, orig)


def guarded(share, fn):
    """Run a write action between two reads of every other share; any difference is a loud stop."""
    before = other_shares(share)
    if before is None:
        print("REFUSED: the other shares and their NFS rules could not be measured; nothing written")
        return 1
    rc = fn(share)
    after = other_shares(share)
    if after is None or after != before:
        print("LOUD STOP: another share or its NFS rules differ after the change (or could not be read back). "
              "Do not continue; inspect DSM by hand.")
        return 3
    print(f"other shares unchanged ({len(before)} compared)")
    return rc


def main():
    rc, canary = _main()
    if rc and canary:  # every failed open or close says so, also a failed login or an unreadable share list
        print(STILL_OPEN)
    return rc


def _main():
    """(exit code, True when a --canary-nfs run reached the NAS)."""
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("--share", default="family-photos")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--canary-nfs", choices=("ro", "rw"), help="gezin-test only: open (rw) or close (ro) NFS writing")
    a = ap.parse_args()
    if a.share not in WRITE_SHARES:
        print("bad share name: only " + " and ".join(sorted(WRITE_SHARES)) + " are allowed")
        return 2, False
    if a.preflight and a.execute:
        print("REFUSED: --preflight and --execute together; run them as two separate commands")
        return 2, False
    if a.rollback and a.share not in CANARIES:
        print("REFUSED: --rollback is for the canaries (fp-canary, gezin-test) only. An empty real share is left standing (harmless); "
              "removing it is done by hand in DSM after someone has looked. Nothing was sent.")
        return 2, False
    if a.canary_nfs and (a.share != "gezin-test" or a.rollback or a.preflight):
        print("REFUSED: --canary-nfs is for gezin-test only, without --rollback or --preflight. Nothing was sent.")
        return 2, False
    if a.canary_nfs and not a.execute:
        print(f"DRY-RUN: would set the NFS rule of gezin-test to {a.canary_nfs} for {', '.join(NODES)}. Nothing sent.")
        return 0, False
    print(f"mode={'EXECUTE' if a.execute else 'DRY-RUN'} share={a.share} action={'rollback' if a.rollback else 'apply'}")
    if not (a.execute or a.preflight) and a.rollback:
        print("would refuse unless the share usage is a real number exactly 0")
        print("would list own snapshots (desc must be the script's own, none locked, no foreign ones) and delete only those")
        print("would remove the NFS rules: SYNO.Core.FileServ.NFS.SharePrivilege 1 save rule=[]")
        print("would keep the old NFS rule list and put exactly that list back on any failure after the removal")
        print("would re-check usage and snapshots after the rules are gone")
        print("would delete the share: SYNO.Core.Share 1 delete (last)")
        print("nothing sent.")
        return 0, False
    if not (a.execute or a.preflight):
        for name, api, ver, method, args in steps(a.share):
            print(f"would {name}: {api} {ver} {method} " + " ".join(x if len(x) < 70 else x[:67] + "..." for x in args))
        print("nothing sent. Next: --preflight, then --share fp-canary --execute, then rollback, then the real share.")
        return 0, False
    if not login():
        print("FAIL login; stopped")
        return 2, bool(a.canary_nfs)
    try:
        ok, lines = preflight(a.share)
        print("\n".join(lines))
        if a.preflight:
            return 0 if ok else 1, bool(a.canary_nfs)
        if a.rollback:
            return guarded(a.share, rollback), bool(a.canary_nfs)
        if a.canary_nfs:
            return guarded(a.share, lambda sh: canary_nfs(sh, a.canary_nfs)), bool(a.canary_nfs)
        if not ok or any("exists=True" in x for x in lines):
            print("REFUSED: preflight not ok or the share already exists")
            return 1, bool(a.canary_nfs)
        return guarded(a.share, execute), bool(a.canary_nfs)
    finally:
        _dsm("logout")


if __name__ == "__main__":
    sys.exit(main())
