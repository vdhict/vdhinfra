#!/usr/bin/env python3
"""Daily forge posture readback (wq-168, Argus R2, tsk-2026-12-20-195): T1 rules and T3 after a Forgejo upgrade.

T1: every branch and tag protection rule on the forge (who may push and force-push, deploy keys, merge allow-list, admins) is read
    read-only from forge-pg and compared with hack/ops/forge-t1-baseline.json (the state Argus accepted in
    chg-2026-10-05-031). A rule added, removed or changed is DRIFT (rc 1). Users are shown by name, never a secret.
T3: after the Forgejo pod (re)started, a green run of the T3 repo (print3d-mini, ci.yml carries scripts/ci/prove-job-token.sh,
    the job-token push-refused probe) must exist that started after the pod did; else T3 DUE (rc 3).
rc 0 clean (heartbeat written), 1 drift, 2 cannot read, 3 T3 due. Nothing secret is printed.
Usage: forge-t1-readback.py [--baseline PATH] [--write-baseline] [--heartbeat PATH]
"""
import argparse, calendar, json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

HERE = os.path.dirname(os.path.abspath(__file__))
T3_REPO = "VDHICT/print3d-mini"
SEP = chr(124)


def fetch(fat):
    users = {}
    for row in fat.sql('select id||chr(124)||lower_name from "user"').splitlines():
        i, n = row.split(SEP, 1)
        users[int(i)] = n
    names = lambda raw: sorted(users.get(i, "uid%d" % i) for i in (json.loads(raw or "[]") or []))
    rules = []
    # Force-push right: Forgejo 15 has no force-push columns (measured 2026-12-22: protected_branch has only can_push),
    # so the readback records the push right as the upper bound of who could force-push (can_push, whitelist users/teams, deploy keys). It is recorded
    # explicitly (source "push-right-proxy"); if a Forgejo upgrade adds separate columns the source flips and that is drift.
    n_fp = int(fat.sql("select count(*) from information_schema.columns where table_schema=current_schema() and table_name=%s "
                       "and column_name in ('enable_force_push','enable_force_push_allowlist','force_push_allowlist_user_i_ds',"
                       "'force_push_allowlist_team_i_ds')" % fat.lit("protected_branch")).strip() or 0)
    if n_fp not in (0, 4):
        raise RuntimeError("partial force-push schema")  # unreadable (rc 2), never a silent pass
    fp_col = n_fp == 4
    q = ("select r.owner_name||chr(47)||r.name, pb.branch_name, pb.can_push, pb.enable_whitelist, pb.whitelist_deploy_keys, "
         "pb.apply_to_admins, pb.enable_merge_whitelist, coalesce(pb.whitelist_user_i_ds,'[]'), coalesce(pb.whitelist_team_i_ds,'[]'), "
         "coalesce(pb.merge_whitelist_user_i_ds,'[]')" + (", pb.enable_force_push, pb.enable_force_push_allowlist, "
         "coalesce(pb.force_push_allowlist_user_i_ds,'[]'), coalesce(pb.force_push_allowlist_team_i_ds,'[]')" if fp_col else "") + " from protected_branch pb join repository r on r.id=pb.repo_id")
    for row in fat.sql(_join(q)).splitlines():
        f = row.split(SEP)
        rules.append({"repo": f[0].lower(), "kind": "branch", "rule": f[1], "can_push": f[2], "whitelist": f[3],
                      "deploy_keys": f[4], "admins": f[5], "merge_whitelist": f[6], "push_users": names(f[7]),
                      "push_teams": (json.loads(f[8]) or []), "merge_users": names(f[9])})
        if fp_col:
            rules[-1].update({"force_push_source": "column", "force_push": f[10], "force_push_allowlist": f[11],
                              "force_push_users": names(f[12]), "force_push_teams": (json.loads(f[13]) or []),
                              "force_push_deploy_keys": f[4]})
        else:  # no force-push setting on this Forgejo: upper bound = push right (a proxy, not proof of enforcement; the posture scan's forge push audit tests behaviour)
            rules[-1].update({"force_push_source": "push-right-proxy", "force_push": f[2],
                              "force_push_users": rules[-1]["push_users"], "force_push_teams": rules[-1]["push_teams"],
                              "force_push_deploy_keys": f[4]})
    qt = ("select r.owner_name||chr(47)||r.name||chr(124)||pt.name_pattern||chr(124)||coalesce(pt.allowlist_user_i_ds,'[]')||chr(124)||"
          "coalesce(pt.allowlist_team_i_ds,'[]') from protected_tag pt join repository r on r.id=pt.repo_id")
    for row in fat.sql(qt).splitlines():
        f = row.split(SEP)
        rules.append({"repo": f[0].lower(), "kind": "tag", "rule": f[1], "push_users": names(f[2]), "push_teams": (json.loads(f[3]) or [])})
    return sorted(rules, key=lambda r: (r["repo"], r["kind"], r["rule"]))


def _join(q):
    sel, frm = q.split(" from ", 1)
    cols = sel[len("select "):].split(", ")
    return "select " + "||chr(124)||".join("(%s)::text" % c for c in cols) + " from " + frm


def key(r):
    return (r["repo"], r["kind"], r["rule"])


def diff(base, live):
    b, l = {key(r): r for r in base}, {key(r): r for r in live}
    out = []
    for k in sorted(set(b) | set(l)):
        if k not in l:
            out.append("REMOVED %s %s %r" % k)
        elif k not in b:
            out.append("ADDED %s %s %r" % k)
        elif b[k] != l[k]:
            fields = [f for f in sorted(set(b[k]) | set(l[k])) if b[k].get(f) != l[k].get(f)]
            out.append("CHANGED %s %s %r: %s" % (k + (", ".join("%s %s -> %s" % (f, b[k].get(f), l[k].get(f)) for f in fields),)))
    return out


def t3_state(fat):
    """(pod start epoch, newest green T3-repo run epoch after it or None) from the live forge."""
    start = fat.kubectl("get", "pod", "-l", "app.kubernetes.io/name=forgejo", "-o", "jsonpath={.items[0].status.startTime}").decode().strip()
    t0 = calendar.timegm(time.strptime(start, "%Y-%m-%dT%H:%M:%SZ"))
    n = fat.sql("select count(*) from action_run ar join repository r on r.id=ar.repo_id where r.owner_name||chr(47)||r.name=%s "
                "and ar.status=1 and ar.created>=%d and ar.ref like %s" % (fat.lit(T3_REPO), t0, fat.lit("refs/heads/main")))
    return start, int(n or 0)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", default=os.path.join(HERE, "forge-t1-baseline.json"))
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--heartbeat")
    ap.add_argument("--no-t3", action="store_true")
    a = ap.parse_args(argv)
    import forge_admin_token as fat
    try:
        live = fetch(fat)
    except Exception as e:  # noqa: BLE001  cannot read = rc 2, never a pass
        print("T1 UNREADABLE: %s" % type(e).__name__)
        return 2
    if a.write_baseline:
        json.dump(live, open(a.baseline, "w"), indent=1, sort_keys=True)
        print("baseline written: %d rules" % len(live))
        return 0
    base = json.load(open(a.baseline))
    d = diff(base, live)
    print("T1: %d rules read, baseline %d, %s" % (len(live), len(base), "DRIFT %d" % len(d) if d else "identical"))
    for line in d:
        print("  " + line)
    rc = 1 if d else 0
    if not a.no_t3:
        try:
            start, n = t3_state(fat)
            print("T3: forgejo pod started %s; green main runs of %s since: %d%s" % (start, T3_REPO, n, "" if n else " -> T3 DUE"))
            if not n and rc == 0:
                rc = 3
        except Exception as e:  # noqa: BLE001
            print("T3 UNREADABLE: %s" % type(e).__name__)
            rc = rc or 2
    if rc == 0 and a.heartbeat:
        open(a.heartbeat, "w").write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
