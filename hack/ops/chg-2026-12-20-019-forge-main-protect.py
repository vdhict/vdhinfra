#!/usr/bin/env python3
"""chg-2026-12-20-019 (tsk-2026-10-30-021 point 12, Heph): branch protection on `main` for every forge repo that has
none (32 of 45 on 2026-12-20). Same shape as P1 rule (a) of chg-2026-11-13-002 (proven there in tests T1-T8), with
the team's own push identity added: main push allowlist = sheijden + admforgejo + deploy keys, force push and deletion
refused for everyone (apply_to_admins). Measured pushers on these repos over 60 days: org deploy keys (vdhict, mypka),
admforgejo, sheijden; nobody else, so no workflow is cut off.

Usage: chg-2026-12-20-019-forge-main-protect.py test            throwaway repo, same rule, T1-T3, repo deleted
       chg-2026-12-20-019-forge-main-protect.py apply           the rule on every repo without protection, read back
       chg-2026-12-20-019-forge-main-protect.py undo            removes exactly the `main` rules this change made
Token: short-lived admforgejo CLI token (as P1), deleted by SQL in a finally block, proven dead (401).
"""
import datetime
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("p1", os.path.join(HERE, "chg-2026-11-13-002-p1-protect.py"))
p1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p1)
log, sql, lit, Api = p1.log, p1.sql, p1.lit, p1.Api
USERS = ["sheijden", "admforgejo"]
RULE = {"rule_name": "main", "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": USERS,
        "push_whitelist_deploy_keys": True, "apply_to_admins": True}
MARK = "chg-2026-12-20-019"


def unprotected():
    rows = sql("SELECT r.id||'|'||r.owner_name||'/'||r.name FROM repository r WHERE r.id NOT IN "
               "(SELECT repo_id FROM protected_branch) AND NOT r.is_archived ORDER BY r.id")
    return [tuple(x.split("|", 1)) for x in rows.splitlines() if x]


def mint():
    name = "%s-%s" % (MARK, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = p1.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                "--username", p1.USER, "--token-name", name, "--scopes", "write:repository,write:organization", "--raw").strip()
    log("minted %s token %s, value not shown" % (p1.USER, name))
    return name, tok


def test(scratch):
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    full = "%s/heph-bp-throwaway-%s" % (p1.ORG, ts)
    name, tok = mint()
    api = Api(tok)
    env, askpass = p1.admin_env(scratch, tok)
    ok = True
    try:
        code, _ = api("POST", "/orgs/%s/repos" % p1.ORG, {"name": full.split("/")[1], "private": True, "auto_init": True,
                                                          "default_branch": "main", "description": "%s throwaway" % MARK})
        log("create %s -> HTTP %s" % (full, code))
        code, j = api("POST", "/repos/%s/branch_protections" % full, RULE)
        log("rule main -> HTTP %s" % code)
        ok = ok and code == 201
        wd = os.path.join(scratch, "bp-wd-%s" % ts)
        url = "%s/%s.git" % (p1.FORGE, full)
        subprocess.run(["git", "clone", "-q", url, wd], env=env, check=True, capture_output=True)
        head0 = subprocess.run(["git", "-C", wd, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        def commit(m):
            subprocess.run(["git", "-C", wd, "-c", "user.name=heph", "-c", "user.email=heph@invalid", "commit", "-q",
                            "--allow-empty", "-m", m], check=True)
        commit("T1 ff")
        rc, msg = p1.git(["-C", wd, "push", url, "HEAD:refs/heads/main"], env)
        log("T1 admin-token ff push main (expect accepted): rc %s" % rc); ok = ok and rc == 0
        subprocess.run(["git", "-C", wd, "reset", "-q", "--hard", head0], check=True)
        commit("T2 force")
        rc, msg = p1.git(["-C", wd, "push", "--force", url, "HEAD:refs/heads/main"], env)
        log("T2 admin-token force push main (expect refused): rc %s %s" % (rc, msg[:80])); ok = ok and rc != 0
        rc, msg = p1.git(["-C", wd, "push", url, ":refs/heads/main"], env)
        log("T3 admin-token delete main (expect refused): rc %s %s" % (rc, msg[:80])); ok = ok and rc != 0
    finally:
        code, _ = api("DELETE", "/repos/%s" % full)
        log("throwaway deleted -> HTTP %s" % code)
        p1.revoke(name, api)
        shutil.rmtree(os.path.join(scratch, "bp-wd-%s" % ts), ignore_errors=True)
    log("RESULT %s" % ("OK" if ok else "FAIL"))
    return ok


def apply(undo=False):
    name, tok = mint()
    api = Api(tok)
    ok = True
    try:
        if undo:
            rows = sql("SELECT r.owner_name||'/'||r.name FROM protected_branch pb JOIN repository r ON r.id=pb.repo_id WHERE "
                       "pb.branch_name='main' AND pb.whitelist_user_i_ds=(SELECT '['||string_agg(id::text, ',' ORDER BY id)||']' "
                       "FROM \"user\" WHERE lower_name IN ('sheijden','admforgejo')) AND r.id NOT IN (SELECT repo_id FROM protected_branch WHERE branch_name='**')")
            for full in [x for x in rows.splitlines() if x]:
                code, _ = api("DELETE", "/repos/%s/branch_protections/main" % full)
                log("undo %s -> HTTP %s" % (full, code)); ok = ok and code == 204
        else:
            todo = unprotected()
            log("repos without any protection: %d" % len(todo))
            for rid, full in todo:
                code, j = api("POST", "/repos/%s/branch_protections" % full, RULE)
                row = sql("SELECT can_push||'/'||enable_whitelist||'/'||whitelist_user_i_ds||'/'||whitelist_deploy_keys||'/'||apply_to_admins "
                          "FROM protected_branch WHERE repo_id=%s AND branch_name='main'" % rid)
                good = code == 201 and row.startswith("true/true/")
                ok = ok and good
                log("%-42s HTTP %s readback %s %s" % (full, code, row, "OK" if good else "FAIL"))
            log("repos without protection after: %d" % len(unprotected()))
    finally:
        p1.revoke(name, api)
    log("RESULT %s" % ("OK" if ok else "FAIL"))
    return ok


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "test":
        d = tempfile.mkdtemp(prefix="bp-")
        try:
            sys.exit(0 if test(d) else 1)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    elif mode in ("apply", "undo"):
        sys.exit(0 if apply(mode == "undo") else 1)
    sys.exit(__doc__)
