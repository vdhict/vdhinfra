#!/usr/bin/env python3
"""chg-2026-11-04-012 (tsk-2026-11-02-075): rename a forge repository, keeping Forgejo's redirect from the old name.

Token route of chg-2026-11-04-006: a short-lived admforgejo token minted by the Forgejo CLI (write:repository),
deleted by SQL in a finally block and proven dead (401). Readback: the new name answers 200 with the same repo id,
the old name is served by the redirect (repo_redirect row), the branch head is unchanged.
Rollback: run again with the names swapped.
Nothing secret is printed.

Usage: chg-2026-11-04-012-forge-rename-repo.py <owner> <old-name> <new-name>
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

CHG = "chg-2026-11-04-012"


def head(owner, repo):
    return fpct.head("%s/%s" % (owner, repo), "main")


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    owner, old, new = sys.argv[1:4]
    rid = fpct.repo_id("%s/%s" % (owner, old))
    if not rid or fpct.repo_id("%s/%s" % (owner, new)):
        sys.exit("refusing: %s/%s missing or %s/%s already exists" % (owner, old, owner, new))
    before = head(owner, old)
    print("before: %s/%s id %s main %s" % (owner, old, rid, before))
    name = "%s-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
    print("minted %s token %s (write:repository), value not shown" % (fpct.USER, name))
    try:
        st, r = grant.api(tok, "PATCH", "/repos/%s/%s" % (owner, old), {"name": new})
        print("rename: HTTP %d" % st)
        st_new, r_new = grant.api(tok, "GET", "/repos/%s/%s" % (owner, new))
        print("new name: HTTP %d id %s private %s" % (st_new, (r_new or {}).get("id"), (r_new or {}).get("private")))
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    redirect = fpct.sql("SELECT count(*) FROM repo_redirect WHERE lower_name=%s AND redirect_repo_id=%s" % (
        fpct.lit(old.lower()), rid))
    after = head(owner, new)
    print("after: %s/%s id %s main %s; redirect rows from old name %s" % (owner, new, fpct.repo_id("%s/%s" % (owner, new)),
                                                                        after, redirect))
    ok = st == 200 and st_new == 200 and str((r_new or {}).get("id")) == str(rid) and after == before and redirect == "1"
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
