#!/usr/bin/env python3
"""chg-2026-11-04-003: rename forge user `sander` (id 10, chg-2026-11-03-005) to `sheijden` (Larry 070014).

Same route as chg-005: one admforgejo CLI token (write:admin), POST /admin/users/sander/rename, token deleted by SQL,
read back. The user keeps its id, so key 32 and the VDHICT owners membership stay. No password is set here.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("c005", os.path.join(HERE, "chg-2026-11-03-005-forge-user-sander.py"))
c005 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c005)

TOKEN_NAME = "chg-2026-11-04-003-tmp"


def main():
    taken = c005.sql("SELECT count(*) FROM \"user\" WHERE lower_name='sheijden'")
    redirect = c005.sql("SELECT count(*) FROM user_redirect WHERE lower_name='sheijden'")
    uid = c005.sql("SELECT id FROM \"user\" WHERE lower_name='sander'")
    print("before: sander id %s; sheijden users %s, redirects %s" % (uid or "-", taken, redirect))
    if taken != "0" or redirect != "0" or not uid:
        sys.exit("refusing: sheijden not free or sander missing")
    tok = c005.run("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                   "--username", "admforgejo", "--token-name", TOKEN_NAME, "--scopes", "write:admin", "--raw").strip()
    print("minted admforgejo token %s (write:admin), value not shown" % TOKEN_NAME)
    code = 0
    try:
        code, _ = c005.api(tok, "POST", "/admin/users/sander/rename", {"new_username": "sheijden"})
        print("rename sander -> sheijden: HTTP %d" % code)
    finally:
        print("delete tmp token by SQL: %s" % c005.sql(
            "DELETE FROM access_token WHERE name='%s' AND uid=(SELECT id FROM \"user\" WHERE lower_name='admforgejo')" % TOKEN_NAME))
        print("tmp token rows left: %s" % c005.sql("SELECT count(*) FROM access_token WHERE name='%s'" % TOKEN_NAME))
        tok = None
    print("readback user: %s" % c005.sql(
        "SELECT id||' '||lower_name||' admin='||is_admin||' must_change='||must_change_password||' prohibit_login='||prohibit_login FROM \"user\" WHERE id=%s" % uid))
    print("readback keys: %s" % c005.sql("SELECT id||' '||name||' '||fingerprint FROM public_key WHERE owner_id=%s" % uid))
    print("readback team: %s" % c005.sql(
        "SELECT o.lower_name||'/'||t.lower_name FROM team_user tu JOIN team t ON t.id=tu.team_id JOIN \"user\" o ON o.id=t.org_id WHERE tu.uid=%s" % uid))
    print("redirect sander -> id: %s" % (c005.sql("SELECT redirect_user_id FROM user_redirect WHERE lower_name='sander'") or "none"))
    ok = code == 204 and c005.sql("SELECT lower_name FROM \"user\" WHERE id=%s" % uid) == "sheijden"
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
