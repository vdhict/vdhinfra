#!/usr/bin/env python3
"""Push refs to one forge repository with a short-lived, one-repo token minted by the Forgejo CLI.

Replaces the minting in forge-push-short-token.py since 2026-11-03 15:20Z: admforgejo has security keys enrolled, so
the API refuses its basic auth (token create/delete need basic auth). Route (chg-2026-11-03-006):
1. `forgejo admin user generate-access-token --raw` inside the forge pod (scope write:repository); the value lives
   only in this process and in the environment of the git children (GIT_ASKPASS script holds no secret);
2. restrict it to the one target repository with a row in access_token_resource_repo (the same table the API's
   `repositories` option writes), then PROVE the restriction: ls-remote on a control repository must be refused;
3. push (fast-forward only), then delete the token row and its restriction rows by SQL in a finally block, and prove
   it is gone: the public API answers 401 for it and no row is left.
Readbacks come from the forge DB (branch table). Nothing secret is printed or written to disk.

Usage: forge-push-cli-token.py <chg> <owner/repo> <git-dir> <scratch-dir> <control-owner/repo> <branch>=<sha> [...]
"""
import datetime
import os
import stat
import subprocess
import sys
import tempfile
import time
import importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpst", os.path.join(HERE, "forge-push-short-token.py"))
fpst = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fpst)

USER = "admforgejo"


def kc(*args, stdin=None):
    return subprocess.run(["kubectl", "-n", "devtools", *args], input=stdin, capture_output=True, check=True).stdout.decode()


def pg_primary():
    # 2026-11-24: forge-pg-1 had become a replica after a CNPG failover; never hard-code the instance.
    pods = kc("get", "pod", "-l", "cnpg.io/cluster=forge-pg,cnpg.io/instanceRole=primary",
              "-o", "jsonpath={.items[*].metadata.name}").split()
    if len(pods) != 1:
        sys.exit("forge-pg primary not unique: %s; refusing" % pods)
    return pods[0]


PG = None


def sql(statement, write=False):
    global PG
    PG = PG or pg_primary()
    pre = "" if write else "SET default_transaction_read_only=on; "
    out = kc("exec", PG, "-c", "postgres", "--", "psql", "-U", "postgres", "-d", "forgejo", "-At", "-q",
             "-c", pre + statement)
    return out.strip()


def lit(s):
    return "'" + s.replace("'", "''") + "'"


def repo_id(full):
    o, r = full.lower().split("/", 1)
    return sql("SELECT id FROM repository WHERE lower(owner_name)=%s AND lower_name=%s" % (lit(o), lit(r)))


def head(full, branch):
    o, r = full.lower().split("/", 1)
    return sql("SELECT b.commit_id FROM branch b JOIN repository r ON r.id=b.repo_id WHERE lower(r.owner_name)=%s "
               "AND r.lower_name=%s AND b.name=%s AND NOT b.is_deleted" % (lit(o), lit(r), lit(branch)))


def main():
    if len(sys.argv) < 7:
        sys.exit(__doc__)
    chg, target, gitdir, scratch, control = sys.argv[1:6]
    refs = dict(a.split("=", 1) for a in sys.argv[6:])
    for b, want in refs.items():
        have = subprocess.run(["git", "-C", gitdir, "rev-parse", "refs/heads/" + b], capture_output=True, text=True,
                              check=True).stdout.strip()
        if have != want:
            sys.exit("local %s is %s, expected %s; refusing" % (b, have, want))
    rid, cid = repo_id(target), repo_id(control)
    if not rid or not cid or rid == cid:
        sys.exit("target or control repository not found / identical; refusing")
    for b in refs:
        print("remote %s before: %s" % (b, head(target, b) or "absent"))

    name = "%s-push-%s" % (chg, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
    print("minted %s token %s (write:repository), value not shown" % (USER, name))
    adir = tempfile.mkdtemp(prefix="askpass-", dir=scratch)
    askpass = os.path.join(adir, "askpass.sh")
    rc = 1
    try:
        tid = sql("SELECT id FROM access_token WHERE name=%s" % lit(name))
        sql("INSERT INTO access_token_resource_repo (token_id, repo_id, created_unix) VALUES (%s, %s, %d)" % (
            tid, rid, int(time.time())), write=True)
        # run 2 (16:03Z): the CLI sets resource_all_repos=true, which makes the restriction row ignored
        sql("UPDATE access_token SET resource_all_repos=false WHERE id=%s" % tid, write=True)
        print("restricted token id %s to repo id %s: rows %s" % (
            tid, rid, sql("SELECT count(*) FROM access_token_resource_repo WHERE token_id=%s" % tid)))
        with open(askpass, "w") as f:  # holds no secret: the token comes from the child's environment
            f.write('#!/bin/sh\ncase "$1" in Username*) echo %s;; *) printf \'%%s\\n\' "$FORGE_PUSH_TOKEN";; esac\n' % USER)
        os.chmod(askpass, stat.S_IRWXU)
        env = dict(os.environ, GIT_ASKPASS=askpass, GIT_TERMINAL_PROMPT="0", FORGE_PUSH_TOKEN=tok)
        # Run 1 (16:03Z): ls-remote on the control repo was allowed (site-admin read), so the probe is a WRITE check:
        # push --dry-run asks receive-pack for authorisation and sends nothing.
        b0 = next(iter(refs))
        neg = subprocess.run(["git", "-C", gitdir, "-c", "credential.helper=", "push", "--dry-run",
                              "%s/%s.git" % (fpst.FORGE, control), "refs/heads/%s:refs/heads/atlas-restriction-probe" % b0],
                             env=env, capture_output=True, text=True)
        print("control push --dry-run %s with the token: exit %d (must be refused)" % (control, neg.returncode))
        if neg.returncode == 0:
            raise SystemExit("restriction NOT effective; refusing to push")
        p = subprocess.run(["git", "-C", gitdir, "-c", "credential.helper=", "push", "%s/%s.git" % (fpst.FORGE, target),
                            *["refs/heads/%s:refs/heads/%s" % (b, b) for b in refs]], env=env, capture_output=True, text=True)
        rc = p.returncode
        print("git push exit %d" % rc)
        for line in (p.stdout + p.stderr).splitlines():
            print("  " + line.replace(tok, "[token]"))
    finally:
        sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % lit(name), write=True)
        sql("DELETE FROM access_token WHERE name=%s" % lit(name), write=True)
        print("token rows left: %s; restriction rows left: %s" % (
            sql("SELECT count(*) FROM access_token WHERE name=%s" % lit(name)),
            sql("SELECT count(*) FROM access_token_resource_repo r LEFT JOIN access_token t ON t.id=r.token_id WHERE t.id IS NULL")))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpst.token_status(tok))
        os.unlink(askpass)
        os.rmdir(adir)
        tok = None
    ok = rc == 0
    for b, want in refs.items():
        got = None
        for _ in range(10):
            got = head(target, b)
            if got == want:
                break
            time.sleep(3)
        print("remote %s after: %s (expected %s) %s" % (b, got, want, "MATCH" if got == want else "MISMATCH"))
        ok = ok and got == want
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
