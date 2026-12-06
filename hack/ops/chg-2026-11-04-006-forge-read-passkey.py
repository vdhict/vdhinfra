#!/usr/bin/env python3
"""chg-2026-11-04-006 (tsk-2026-10-13-020): read collaborator `pka-mini-read` (ssh alias forge-read on the Mini) on
VDHICT/passkey-point and mypka-bot/passkey-point-dotnet, the two Passkey Point repos Argus classified team-written on
2026-10-30 (AGR-073, qa_passed 08:44:44Z).

The admin API refuses admforgejo basic auth since 2026-11-03 (security keys), so the call uses a short-lived token
minted by the Forgejo CLI (route of forge-push-cli-token.py), deleted by SQL in a finally block and proven dead (401).
Readback: the API permission per repo, plus the Mini's own view: ls-remote via forge-read must work and a push
--dry-run via forge-read must be refused. Rollback: `--undo` removes the two collaborations the same way.
Nothing secret is printed.
"""
import datetime
import importlib.util
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpct", os.path.join(HERE, "forge-push-cli-token.py"))
fpct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fpct)

CHG = "chg-2026-11-04-006"
READER = "pka-mini-read"
REPOS = ["VDHICT/passkey-point", "mypka-bot/passkey-point-dotnet"]


def api(tok, method, path, body=None):
    # curl, not urllib: macOS local-network privacy blocks python from the LAN (run 1, 08:10Z: no route to host).
    # The token goes in on stdin as a curl config, never argv.
    cfg = 'header = "Authorization: token %s"\nheader = "Content-Type: application/json"\n' % tok
    if body is not None:
        cfg += "data = %s\n" % json.dumps(json.dumps(body))
    out = subprocess.run(["curl", "-sS", "-K", "-", "-X", method, "-w", "\n%{http_code}",
                          fpct.fpst.FORGE + "/api/v1" + path], input=cfg, capture_output=True, text=True,
                         timeout=30).stdout
    raw, _, code = out.rpartition("\n")
    try:
        return int(code), json.loads(raw) if raw.strip() else None
    except ValueError:
        return int(code or 0), None


def mini_view(repo):
    url = "git@forge-read:%s.git" % repo
    ls = subprocess.run(["git", "ls-remote", "--heads", url], capture_output=True, text=True, timeout=60)
    print("forge-read ls-remote %s: exit %d, %d heads" % (repo, ls.returncode, len(ls.stdout.splitlines())))
    return ls.returncode == 0


def push_probe(repo, gitdir):
    # A real push of the forge's own main to a new branch. Run 2 (08:11Z): --dry-run exits 0 for a read user, because
    # Forgejo's ssh serv admits readers to receive-pack (AGit refs/for/) and only the pre-receive hook refuses.
    url = "git@forge-read:%s.git" % repo
    subprocess.run(["git", "-C", gitdir, "fetch", "-q", url, "main"], check=True, timeout=120)
    p = subprocess.run(["git", "-C", gitdir, "push", url, "FETCH_HEAD:refs/heads/atlas-read-probe"],
                       capture_output=True, text=True, timeout=60)
    left = subprocess.run(["git", "ls-remote", url, "refs/heads/atlas-read-probe"], capture_output=True, text=True).stdout
    print("forge-read real push %s: exit %d, declined by hook %s, probe branch left %d (must be refused, 0)" % (
        repo, p.returncode, "pre-receive hook declined" in p.stderr, len(left.splitlines())))
    return p.returncode != 0 and not left.strip()


def main():
    undo = "--undo" in sys.argv
    name = "%s-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
    print("minted %s token %s (write:repository), value not shown" % (fpct.USER, name))
    ok = True
    try:
        for r in REPOS:
            print("%s before: %s permission %s" % (r, READER, (api(tok, "GET", "/repos/%s/collaborators/%s/permission" % (r, READER))[1] or {}).get("permission", "none")))
            if undo:
                st, _ = api(tok, "DELETE", "/repos/%s/collaborators/%s" % (r, READER))
            else:
                st, _ = api(tok, "PUT", "/repos/%s/collaborators/%s" % (r, READER), {"permission": "read"})
            print("%s %s: HTTP %d" % (r, "remove" if undo else "add read", st))
            perm = (api(tok, "GET", "/repos/%s/collaborators/%s/permission" % (r, READER))[1] or {}).get("permission", "none")
            print("%s after: %s permission %s" % (r, READER, perm))
            ok = ok and st == 204 and perm == ("none" if undo else "read")
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    if not undo:
        probe_dir = os.path.expanduser("~/Code/pka-wires/passkey-point")
        for r in REPOS:
            ok = mini_view(r) and ok
        ok = push_probe(REPOS[0], probe_dir) and ok
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
