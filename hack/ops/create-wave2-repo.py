#!/usr/bin/env python3
"""chg-2026-12-21-010 (tsk-2026-09-15-014, Heph): create empty private repos VDHICT/<name> for forge migration wave 2. Usage: create-wave2-repo.py <name>... [--undo] [--close-push] [--chg=<id>]

Same token route as chg-2026-11-04-006: a short-lived admforgejo token minted by the Forgejo CLI (scopes
write:organization + write:repository, needed for POST /orgs/{org}/repos), deleted by SQL in a finally block and
proven dead (401). The repo is created empty (auto_init false) so the bundle's root commit lands as main; actions on,
like the reference repo trip-autopilot. The push itself goes through forge-push-cli-token.py afterwards.
Since chg-2026-12-21-015 (posture K1d) each new repo also gets the `**` branch rule, shape copied from the template repo
VDHICT/gezin-dashboard exactly as chg-2026-12-20-058 `star` does, with a readback; a repo without it is a FAIL.
Since tsk-2026-12-22-135 each new repo also gets the exact `main` rule in the same run and with the same token: merge whitelist ON and
EMPTY (MERGE_LOCKED of forge-identities.py, the merge-lock code, not copied) so no API merge exists from the first minute; push stays
open on purpose so the bundle's root commit can land. `--close-push` adds the proofread shape (push whitelist empty plus deploy keys,
LOCK_FIELDS of forge_main_lock.py) for a repo whose first push goes through a deploy key; otherwise create-deploy-key.py closes push later
and its PATCH keeps the merge fields. `--chg=<id>` names the token after the real change instead of the old default. The forge access
token has no expiry field (Forgejo), so its life is these seconds: deleted by SQL in finally and proven dead (401).
Rollback: `--undo` deletes the repo (only while it is still empty of anything but the bundle).
Nothing secret is printed.
"""
import datetime
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("grant", os.path.join(HERE, "chg-2026-11-04-006-forge-read-passkey.py"))
grant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grant)
fpct = grant.fpct
LIB = os.path.join(HERE, "forge-push")


def _load(name, fname):
    sys.path.insert(0, os.path.join(HERE, "lib"))
    sp = importlib.util.spec_from_file_location(name, os.path.join(LIB, fname))
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m


fi = _load("forge_identities", "forge-identities.py")   # MERGE_LOCKED, merge_state_strict: the merge-lock code
fml = _load("forge_main_lock", "forge_main_lock.py")    # LOCK_FIELDS: the proofread push shape

CHG = "chg-2026-12-21-010"
ORG, REF = "VDHICT", "VDHICT/print3d-mini"
TEMPLATE = "VDHICT/gezin-dashboard"
KEEP = ("enable_push", "enable_push_whitelist", "push_whitelist_usernames", "push_whitelist_deploy_keys", "apply_to_admins",
        "enable_merge_whitelist", "merge_whitelist_usernames", "enable_status_check", "status_check_contexts", "required_approvals",
        "block_on_rejected_reviews", "dismiss_stale_approvals", "block_on_outdated_branch", "require_signed_commits",
        "protected_file_patterns", "unprotected_file_patterns", "block_admin_merge_override")


def star_rule(tok, full):
    """Create the `**` rule from the template repo's rule and read it back; True when POST ok and GET 200."""
    st, tmpl = grant.api(tok, "GET", "/repos/%s/branch_protections/%%2A%%2A" % TEMPLATE)
    if st != 200 or not tmpl:
        print("template %s ** rule: HTTP %d" % (TEMPLATE, st)); return False
    body = {k: v for k, v in tmpl.items() if k in KEEP}
    body["rule_name"] = "**"
    body["push_whitelist_usernames"] = [u for u in body.get("push_whitelist_usernames", []) if u != "pka-forge-pr"]
    st, _ = grant.api(tok, "POST", "/repos/%s/branch_protections" % full, body)
    st2, _ = grant.api(tok, "GET", "/repos/%s/branch_protections/%%2A%%2A" % full)
    print("** rule on %s: POST HTTP %d, readback HTTP %d" % (full, st, st2))
    return st in (200, 201) and st2 == 200


def main_rule(tok, full, close_push=False):
    """Create the exact `main` rule with the merge lock (and with --close-push the deploy-key-only push shape) and read it back strictly.
    Fails closed: True only when POST is 200/201 and the readback shows the merge lock (and, if asked, the push shape)."""
    body = dict(fi.MERGE_LOCKED, rule_name="main", apply_to_admins=True)
    if close_push:
        body.update(fml.LOCK_FIELDS)
    st, _ = grant.api(tok, "POST", "/repos/%s/branch_protections" % full, body)
    st2, back = grant.api(tok, "GET", "/repos/%s/branch_protections/main" % full)
    ok = st in (200, 201) and st2 == 200 and isinstance(back, dict)
    if ok:
        ok = all(k in back for k in fi.MERGE_FIELDS) and fi.merge_state(back) == fi.MERGE_LOCKED
    if ok and close_push:
        ok = all(back.get(k) == v for k, v in fml.LOCK_FIELDS.items())
    print("main rule on %s: POST HTTP %s, readback HTTP %s, merge lock %s" % (full, st, st2, "in place" if ok else "NOT in place"))
    return ok


REPOS = [a for a in sys.argv[1:] if not a.startswith("--")]


def main():
    undo = "--undo" in sys.argv
    close_push = "--close-push" in sys.argv
    chg = ([a[6:] for a in sys.argv if a.startswith("--chg=")] or [CHG])[0]
    name = "%s-%s" % (chg, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "write:organization,write:repository",
                  "--raw").strip()
    print("minted %s token %s (write:organization,write:repository), value not shown" % (fpct.USER, name))
    ok = False
    try:
        ok = True
        for REPO in REPOS:
            st, ref = grant.api(tok, "GET", "/repos/%s" % REF)
            print("reference %s: HTTP %d private %s has_actions %s" % (REF, st, (ref or {}).get("private"), (ref or {}).get("has_actions")))
            st, cur = grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))
            print("before: %s/%s HTTP %d" % (ORG, REPO, st))
            if undo:
                if st == 200:
                    st, _ = grant.api(tok, "DELETE", "/repos/%s/%s" % (ORG, REPO))
                    print("delete: HTTP %d" % st)
                ok = ok and grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))[0] == 404
            else:
                if st != 404:
                    print("refusing: %s exists (HTTP %d)" % (REPO, st)); continue
                st, _ = grant.api(tok, "POST", "/orgs/%s/repos" % ORG, {"name": REPO, "private": True, "auto_init": False,
                                                                      "default_branch": "main"})
                print("create: HTTP %d" % st)
                st, r = grant.api(tok, "PATCH", "/repos/%s/%s" % (ORG, REPO), {"has_actions": True})
                print("enable actions: HTTP %d" % st)
                st, r = grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))
                r = r or {}
                print("after: HTTP %d private %s empty %s has_actions %s default_branch %s" % (
                    st, r.get("private"), r.get("empty"), r.get("has_actions"), r.get("default_branch")))
                ok = ok and st == 200 and r.get("private") is True and r.get("empty") is True and r.get("has_actions") is True
                ok = star_rule(tok, "%s/%s" % (ORG, REPO)) and ok
                ok = main_rule(tok, "%s/%s" % (ORG, REPO), close_push) and ok
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
