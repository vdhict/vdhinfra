#!/usr/bin/env python3
"""Daily forge posture readback (wq-168, Argus R2, tsk-2026-12-20-195): T1 rules and T3 after a Forgejo upgrade.

T1: every branch and tag protection rule on the forge (who may push, deploy keys, merge allow-list, admins) is read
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
    # Force-push: Forgejo v15.0.9 refuses it on every branch under any protection rule (hook_pre_receive.go, measured 2026-12-22);
    # there is no force-push column or whitelist. So the readback does not report a force-push right, it reports COVERAGE:
    # which default branches sit under a rule (see coverage()).
    q = ("select r.owner_name||chr(47)||r.name, pb.branch_name, pb.can_push, pb.enable_whitelist, pb.whitelist_deploy_keys, "
         "pb.apply_to_admins, pb.enable_merge_whitelist, coalesce(pb.whitelist_user_i_ds,'[]'), coalesce(pb.whitelist_team_i_ds,'[]'), "
         "coalesce(pb.merge_whitelist_user_i_ds,'[]')" + " from protected_branch pb join repository r on r.id=pb.repo_id")
    for row in fat.sql(_join(q)).splitlines():
        f = row.split(SEP)
        rules.append({"repo": f[0].lower(), "kind": "branch", "rule": f[1], "can_push": f[2], "whitelist": f[3],
                      "deploy_keys": f[4], "admins": f[5], "merge_whitelist": f[6], "push_users": names(f[7]),
                      "push_teams": (json.loads(f[8]) or []), "merge_users": names(f[9])})
    qt = ("select r.owner_name||chr(47)||r.name||chr(124)||pt.name_pattern||chr(124)||coalesce(pt.allowlist_user_i_ds,'[]')||chr(124)||"
          "coalesce(pt.allowlist_team_i_ds,'[]') from protected_tag pt join repository r on r.id=pt.repo_id")
    for row in fat.sql(qt).splitlines():
        f = row.split(SEP)
        rules.append({"repo": f[0].lower(), "kind": "tag", "rule": f[1], "push_users": names(f[2]), "push_teams": (json.loads(f[3]) or [])})
    return sorted(rules, key=lambda r: (r["repo"], r["kind"], r["rule"]))


def _tokens(pat):
    """Pattern tokens, gobwas/glob style with separator '/': ** any run, * run without '/', ? one char but '/'.
    Character classes, braces and escapes are not translated: ValueError (reported as drift, never guessed)."""
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**", i):
            if not out or out[-1] != ("dstar",):
                out.append(("dstar",))
            i += 2
        elif pat[i] == "*":
            if not out or out[-1] not in (("star",), ("dstar",)):
                out.append(("star",))
            i += 1
        elif pat[i] == "?":
            out.append(("any1",)); i += 1
        elif pat[i] in "[{\\":
            raise ValueError("unsupported glob syntax %r" % pat[i])
        else:
            out.append(("lit", pat[i])); i += 1
    return out


def _match(tokens, text):
    """Linear-time matcher: set of token positions, O(len(text) * len(tokens)), no backtracking."""
    def close(states):
        todo = list(states)
        while todo:
            t = todo.pop()
            if t < len(tokens) and tokens[t][0] in ("star", "dstar") and t + 1 not in states:
                states.add(t + 1); todo.append(t + 1)
        return states
    cur = close({0})
    for ch in text:
        nxt = set()
        for t in cur:
            if t >= len(tokens):
                continue
            k = tokens[t]
            if k[0] == "lit" and k[1] == ch or k[0] == "any1" and ch != "/":
                nxt.add(t + 1)
            elif k[0] == "dstar" or k[0] == "star" and ch != "/":
                nxt.add(t)
        cur = close(nxt)
        if not cur:
            return False
    return len(tokens) in cur


def schema_force_columns(fat):
    """Force-push-like columns on protected_branch. Forgejo v15.0.9 has none; any that appear mean the model changed: DRIFT."""
    out = fat.sql("select column_name from information_schema.columns where table_schema=current_schema() and "
                  "table_name=%s and column_name ilike %s order by 1" % (fat.lit("protected_branch"), fat.lit("%force%")))
    return [c for c in out.splitlines() if c.strip()]


def coverage(rules, repos):
    """Sorted 'repo:branch' of default branches under no branch rule (force-push is refused on every protected branch), plus
    'repo:rule (unsupported pattern)' for a rule whose glob cannot be translated: drift with a clear reason."""
    pats, bad = {}, []
    for r in rules:
        if r["kind"] == "branch":
            try:
                pats.setdefault(r["repo"].lower(), []).append(_tokens(r["rule"]))
            except ValueError:
                bad.append("%s:%s (unsupported pattern)" % (r["repo"].lower(), r["rule"]))
    gaps = ["%s:%s" % (repo.lower(), br) for repo, br in repos
            if not any(_match(t, br) for t in pats.get(repo.lower(), []))]
    return sorted(gaps + bad)


def default_branches(fat):
    out = []
    for row in fat.sql("select owner_name||chr(47)||name||chr(124)||default_branch from repository where not is_empty").splitlines():
        repo, br = row.split(SEP, 1)
        out.append((repo, br))
    return out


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
        try:
            cols = schema_force_columns(fat)
        except Exception as e:  # noqa: BLE001
            print("SCHEMA UNREADABLE: %s" % type(e).__name__)
            return 2
        if cols:
            print("baseline NOT written: force-push columns on protected_branch (%s); teach the readback first" % ", ".join(cols))
            return 1
        json.dump(live, open(a.baseline, "w"), indent=1, sort_keys=True)
        print("baseline written: %d rules" % len(live))
        return 0
    base = json.load(open(a.baseline))
    d = diff(base, live)
    print("T1: %d rules read, baseline %d, %s" % (len(live), len(base), "DRIFT %d" % len(d) if d else "identical"))
    for line in d:
        print("  " + line)
    rc = 1 if d else 0
    try:
        cols = schema_force_columns(fat)
        if cols:
            print("  SCHEMA force-push columns appeared on protected_branch: %s (readback must learn them)" % ", ".join(cols))
            rc = 1
    except Exception as e:  # noqa: BLE001
        print("SCHEMA UNREADABLE: %s" % type(e).__name__)
        rc = rc or 2
    try:
        gaps = coverage(live, default_branches(fat))
        print("COVERAGE: force-push is refused on every protected branch (Forgejo 15.0.9); default branches under no rule: %d%s"
              % (len(gaps), "" if not gaps else " -> " + ", ".join(gaps)))
        if gaps:
            rc = 1
    except Exception as e:  # noqa: BLE001
        print("COVERAGE UNREADABLE: %s" % type(e).__name__)
        rc = rc or 2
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
