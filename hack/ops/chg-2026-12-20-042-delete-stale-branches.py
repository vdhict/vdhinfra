#!/usr/bin/env python3
"""chg-2026-12-20-042 (Heph): delete two stale forge branches, each checked as superseded or a finished probe.

Usage: chg-2026-12-20-042-delete-stale-branches.py [--execute]
Dry run (default) lists the branch, its tip on the forge and the `**` rule id. With --execute: the `**` rule of each
repo is renamed for the seconds of the delete (the only way the API lets admins remove a branch the rule protects),
a short-lived admforgejo write:repository token deletes the branch, then the rule is restored in a finally block and
read back. Branch tips stay in the Mini's clones (forge/<branch> refs) until pruned. The token is deleted by SQL and
proven dead by the helper; nothing secret is printed.
"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import forge_admin_token as fat

TODO = [
    ("VDHICT/gezin-dashboard", "mack/2026-12-02-ci-test-cmd-ws"),   # superseded by forge main (test glob, klanthek CI step, ws bump)
    ("VDHICT/doc-extract-local", "ci/wq204-probe-20261202"),        # finished egress probe, 'test branch only' (chg-2026-11-06-005)
]
PRE = "zz-chg-042-parked"


def rule_id(repo):
    rows = fat.sql("select pb.id||chr(124)||pb.branch_name from protected_branch pb join repository r on r.id=pb.repo_id "
                   "where r.owner_name||chr(47)||r.name=%s and pb.branch_name in (%s,%s)" % (fat.lit(repo), fat.lit("**"), fat.lit(PRE)))
    got = [x.split("|", 1) for x in rows.splitlines() if x]
    if len(got) != 1:
        sys.exit("expected exactly one ** rule for %s, got %r" % (repo, got))
    return int(got[0][0]), got[0][1]


def tip(repo, b):
    return fat.sql("select br.commit_id from branch br join repository r on r.id=br.repo_id where r.owner_name||chr(47)||r.name=%s and br.name=%s"
                   % (fat.lit(repo), fat.lit(b))) or "absent"


def main(argv):
    execute = "--execute" in argv
    plan = []
    for repo, b in TODO:
        rid, name = rule_id(repo)
        if name != "**":
            sys.exit("rule %d of %s is still parked as %s: restore it first" % (rid, repo, name))
        print("%s %s tip=%s rule=%d" % (repo, b, tip(repo, b), rid))
        plan.append((repo, b, rid))
    if not execute:
        print("dry run: nothing deleted")
        return 0
    def setrule(i, n):
        fat.sql("update protected_branch set branch_name=%s where id=%d" % (fat.lit(n), i), write=True)
    try:
        for _, _, rid in plan:
            setrule(rid, PRE)
        with fat.temp_token("chg-2026-12-20-042-branches", "write:repository", log=print) as tok:
            for repo, b, _ in plan:
                code, text = fat.pod_api(tok, "DELETE", "/repos/%s/branches/%s" % (repo, b))
                print(repo, b, "-> HTTP", code)
    finally:
        for _, _, rid in plan:
            try:
                setrule(rid, "**")
            except Exception as e:  # noqa: BLE001  one failed restore must not skip the others
                print("RESTORE FAILED for rule %d: %s" % (rid, e))
        print("rules restored:", fat.sql("select id||chr(58)||branch_name||chr(58)||whitelist_user_i_ds from protected_branch where id in (%s)"
                                         % ",".join(str(r) for _, _, r in plan)).replace("\n", "; "))
    for repo, b, _ in plan:
        print("readback", repo, b, tip(repo, b))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
