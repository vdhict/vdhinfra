#!/usr/bin/env python3
"""chg-2026-11-16-002 (tsk-2026-10-30-010): create the empty private repo VDHICT/print3d-mini for the prescan-clean copy of print3d (Larry 070540).

Same token route as chg-2026-11-04-006: a short-lived admforgejo token minted by the Forgejo CLI (scopes
write:organization + write:repository, needed for POST /orgs/{org}/repos), deleted by SQL in a finally block and
proven dead (401). The repo is created empty (auto_init false) so the bundle's root commit lands as main; actions on,
like the reference repo trip-autopilot. The push itself goes through forge-push-cli-token.py afterwards.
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

CHG = "chg-2026-11-16-002"
ORG, REPO, REF = "VDHICT", "print3d-mini", "VDHICT/print3d"


def main():
    undo = "--undo" in sys.argv
    name = "%s-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "write:organization,write:repository",
                  "--raw").strip()
    print("minted %s token %s (write:organization,write:repository), value not shown" % (fpct.USER, name))
    ok = False
    try:
        st, ref = grant.api(tok, "GET", "/repos/%s" % REF)
        print("reference %s: HTTP %d private %s has_actions %s" % (REF, st, (ref or {}).get("private"), (ref or {}).get("has_actions")))
        st, cur = grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))
        print("before: %s/%s HTTP %d" % (ORG, REPO, st))
        if undo:
            if st == 200:
                st, _ = grant.api(tok, "DELETE", "/repos/%s/%s" % (ORG, REPO))
                print("delete: HTTP %d" % st)
            ok = grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))[0] == 404
        else:
            if st != 404:
                sys.exit("refusing: repo already exists (HTTP %d)" % st)
            st, _ = grant.api(tok, "POST", "/orgs/%s/repos" % ORG, {"name": REPO, "private": True, "auto_init": False,
                                                                  "default_branch": "main"})
            print("create: HTTP %d" % st)
            st, r = grant.api(tok, "PATCH", "/repos/%s/%s" % (ORG, REPO), {"has_actions": True})
            print("enable actions: HTTP %d" % st)
            st, r = grant.api(tok, "GET", "/repos/%s/%s" % (ORG, REPO))
            r = r or {}
            print("after: HTTP %d private %s empty %s has_actions %s default_branch %s" % (
                st, r.get("private"), r.get("empty"), r.get("has_actions"), r.get("default_branch")))
            ok = st == 200 and r.get("private") is True and r.get("empty") is True and r.get("has_actions") is True
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
