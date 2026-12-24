#!/usr/bin/env python3
"""The NAS share /volume1/silo for the MinIO to Silo swap (tsk-2026-12-20-121): read | create | remove.

Attended team session only: it signs in to DSM (hack/ha-altijd/README.md: not from an unattended run). `create` makes
one new share with the NFS rule of the share minio, rw for group users and user guest, and reads all of it back. It
never writes to another share. `remove` deletes only our own share, empty and without snapshots.
"""
import importlib.util
import os
import sys

NAME = "silo"
DESC = "Silo object storage, successor of minio (tsk-2026-12-20-121)"
RW = (("local_group", "users"), ("local_user", "guest"))


def load_plan():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ops", "nas-family-photos-plan.py")
    spec = importlib.util.spec_from_file_location("plan", path)
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return plan


def writable(p, group_type, who):
    d = p.data(p.call("SYNO.Core.Share.Permission", "1", "list", f"name={NAME}", f"user_group_type={group_type}",
                      "offset=0", "limit=-1"))
    return d is not None and any(i["name"] == who and i.get("is_writable") for i in d["items"])


def run(p, mode):
    shares = p.list_shares('additional=["share_quota"]')
    before = p.other_shares(NAME)
    rules = p.nfs_load("minio")
    if shares is None or before is None or not rules:
        print("not measured; nothing written")
        return 1
    print("shares:", len(shares), NAME, "exists:", NAME in shares)
    ours = NAME in shares and shares[NAME].get("desc") == DESC
    ok = True
    if mode == "create":
        if NAME in shares:
            print("REFUSED: exists")
            return 1
        r = p.call("SYNO.Core.Share", "1", "create", f"name={NAME}", "shareinfo=" + p.j({
            "name": NAME, "vol_path": "/volume1", "desc": DESC, "enable_recycle_bin": False,
            "enable_share_cow": True, "enable_share_compress": False, "share_quota": 0, "hidden": False}))
        if not r.get("success"):
            print("create failed", r.get("error"))
            return 1
        ok = p.call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save", f"share_name={NAME}",
                    "rule=" + p.j(rules)).get("success")
        for group_type, who in RW:
            p.call("SYNO.Core.Share.Permission", "1", "set", f"name={NAME}", f"user_group_type={group_type}",
                   "permissions=" + p.j([{"name": who, "is_readonly": False, "is_writable": True, "is_deny": False}]))
    elif mode == "remove":
        if NAME not in shares:
            print("absent")
            return 0
        snapshots = p.list_snapshots(NAME)
        if not ours or shares[NAME].get("share_quota_used") != 0 or snapshots is None or snapshots:
            print("REFUSED: not ours, not empty or has snapshots")
            return 1
        ok = (p.call("SYNO.Core.FileServ.NFS.SharePrivilege", "1", "save", f"share_name={NAME}", "rule=[]").get("success")
              and p.call("SYNO.Core.Share", "1", "delete", "name=" + p.j([NAME])).get("success"))
    if mode == "create" or (mode == "read" and ours):
        same = p.same_rules(p.nfs_load(NAME) or [], rules)
        rw = all(writable(p, group_type, who) for group_type, who in RW)
        print("nfs rule equal to minio:", same, "users and guest rw:", rw)
        ok = ok and same and rw
    unchanged = p.other_shares(NAME) == before
    print("other shares unchanged:", unchanged, len(before))
    if not unchanged:
        return 3
    return 0 if ok else 1


def main(argv):
    if len(argv) != 1 or argv[0] not in ("read", "create", "remove"):
        print(__doc__)
        return 64
    plan = load_plan()
    if not plan.login():
        return 2
    try:
        return run(plan, argv[0])
    finally:
        plan._dsm("logout")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
