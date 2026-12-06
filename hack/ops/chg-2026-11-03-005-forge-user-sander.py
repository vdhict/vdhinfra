#!/usr/bin/env python3
"""chg-2026-11-03-005: personal forge user `sander` (no site admin), VDHICT Owners, travel key "yubikey-travel".

Larry 164754 (team choice AGR-120, option 1 of Atlas 163048). Since 2026-11-03 15:20Z admforgejo has security keys
enrolled, so admin basic auth is refused by the API. Route instead:
1. mint ONE admforgejo token with the Forgejo CLI inside the pod (`--raw`); the value lives only in this process;
2. admin API with that token: create `sander` (random password generated here, never stored or printed,
   must_change_password, no site admin), add the public key, add `sander` to team owners (id 1) of VDHICT;
3. delete that one token by id with a targeted SQL DELETE on forge-pg (the token API needs basic auth), read back;
4. read back: user flags, key fingerprint, team membership. Nothing secret is printed or written.
"""
import json
import secrets
import subprocess
import sys

KUBECTL = "kubectl"
NS = "devtools"
OWNERS_TEAM_ID = 1
KEY = ("sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29tAAAAICZYWQMRme/b2J/5W+TN36BM3mxv404/zki++"
       "n6Ca7RUAAAAEnNzaDp5dWJpa2V5LXRyYXZlbA== sander@yubikey-travel")
WANT_FP = "SHA256:r+je3S2gI93+B6pHvYa7rc3QHGAGbrV5mirbhxOcFjE"
TOKEN_NAME = "chg-2026-11-03-005-tmp"


def run(*args, stdin=None):
    return subprocess.run([KUBECTL, "-n", NS, *args], input=stdin, capture_output=True, check=True).stdout.decode()


def q(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def api(tok, method, path, body=None):
    cfg = "request = %s\nurl = %s\nheader = %s\nheader = \"Content-Type: application/json\"\n" % (
        q(method), q("http://127.0.0.1:3000/api/v1" + path), q("Authorization: token " + tok))
    if body is not None:
        cfg += "data = %s\n" % q(json.dumps(body))
    out = run("exec", "-i", "deploy/forgejo", "-c", "forgejo", "--", "curl", "-sS", "-w", "\n%{http_code}", "-K", "-",
              stdin=cfg.encode())
    text, _, code = out.rpartition("\n")
    return int(code), text


def sql(statement):
    return run("exec", "forge-pg-1", "-c", "postgres", "--", "psql", "-U", "postgres", "-d", "forgejo", "-At", "-c",
               statement).strip()


def main():
    tok = run("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
              "--username", "admforgejo", "--token-name", TOKEN_NAME, "--scopes", "write:admin,write:organization",
              "--raw").strip()
    print("minted admforgejo token %s (write:admin, write:organization), value not shown" % TOKEN_NAME)
    rc = 1
    try:
        c, t = api(tok, "POST", "/admin/users", {
            "username": "sander", "email": "sheijden@vdh-ict.nl", "password": secrets.token_urlsafe(32),
            "must_change_password": True, "send_notify": False, "visibility": "private"})
        print("create user sander: HTTP %d" % c)
        if c != 201:
            raise SystemExit("create failed: " + t[:200])
        c, t = api(tok, "POST", "/admin/users/sander/keys", {"key": KEY, "title": "yubikey-travel", "read_only": False})
        kid = json.loads(t).get("id") if c == 201 else None
        print("add key yubikey-travel: HTTP %d id %s fingerprint %s" % (c, kid, json.loads(t).get("fingerprint") if c == 201 else "-"))
        c, _ = api(tok, "PUT", "/teams/%d/members/sander" % OWNERS_TEAM_ID)
        print("add sander to VDHICT owners (team %d): HTTP %d" % (OWNERS_TEAM_ID, c))
        rc = 0
    finally:
        print("delete tmp token by SQL: %s" % sql(
            "DELETE FROM access_token WHERE name='%s' AND uid=(SELECT id FROM \"user\" WHERE lower_name='admforgejo')" % TOKEN_NAME))
        print("tmp token rows left: %s" % sql("SELECT count(*) FROM access_token WHERE name='%s'" % TOKEN_NAME))
        tok = None
    print("readback user: %s" % sql("SELECT lower_name||' admin='||is_admin||' must_change='||must_change_password||' prohibit_login='||prohibit_login FROM \"user\" WHERE lower_name='sander'"))
    print("readback keys: %s" % sql("SELECT k.id||' '||k.name||' '||k.fingerprint FROM public_key k JOIN \"user\" u ON u.id=k.owner_id WHERE u.lower_name='sander'"))
    print("readback team: %s" % sql("SELECT t.lower_name FROM team_user tu JOIN team t ON t.id=tu.team_id JOIN \"user\" u ON u.id=tu.uid WHERE u.lower_name='sander'"))
    fp = sql("SELECT k.fingerprint FROM public_key k JOIN \"user\" u ON u.id=k.owner_id WHERE u.lower_name='sander'")
    print("fingerprint %s" % ("MATCH" if fp == WANT_FP else "MISMATCH (%s)" % fp))
    sys.exit(rc or (fp != WANT_FP))


if __name__ == "__main__":
    main()
