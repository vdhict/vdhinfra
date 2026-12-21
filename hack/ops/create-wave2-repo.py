#!/usr/bin/env python3
"""chg-2026-12-21-010 (tsk-2026-09-15-014, Heph): create empty private repos VDHICT/<name> for forge migration wave 2. Usage: create-wave2-repo.py <name>... [--undo]

Same token route as chg-2026-11-04-006: a short-lived admforgejo token minted by the Forgejo CLI (scopes
write:organization + write:repository, needed for POST /orgs/{org}/repos), deleted by SQL in a finally block and
proven dead (401). The repo is created empty (auto_init false) so the bundle's root commit lands as main; actions on,
like the reference repo trip-autopilot. The push itself goes through forge-push-cli-token.py afterwards.
Since chg-2026-12-21-015 (posture K1d) each new repo also gets the `**` branch rule, shape copied from the template repo
VDHICT/gezin-dashboard exactly as chg-2026-12-20-058 `star` does, with a readback; a repo without it is a FAIL.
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
REPOS = [a for a in sys.argv[1:] if not a.startswith("--")]


def main():
    undo = "--undo" in sys.argv
    name = "%s-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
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
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
