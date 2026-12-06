#!/usr/bin/env python3
"""chg-2026-11-13-002 P1 (Argus review 2026-11-13 section 3): branch + tag protection for VDHICT/cluster-wires,
proven first on a throwaway VDHICT repo with an identical rule set and its own write deploy key (tests T1-T8).

Usage: chg-2026-11-13-002-p1-protect.py test  <scratch-dir> <push-user>   throwaway repo, rules, T1-T8, repo deleted
       chg-2026-11-13-002-p1-protect.py apply <scratch-dir> <push-user>   same rules on VDHICT/cluster-wires, read back

Admin access: a short-lived admforgejo token minted with the Forgejo CLI (as forge-push-cli-token.py), scopes
write:repository + write:organization, deleted by SQL in a finally block and proven dead (401). The token value lives
only in this process; nothing secret is printed or written to disk. The throwaway deploy key is generated in the
scratch dir and moved aside (never deleted) by the caller.

Rules (Argus P1):
  (a) main: push allowlist = <push-user> (the team's MacBook push identity) + deploy keys, apply_to_admins
  (b) runner/**, teamregie/**, cutover/**, main-pre-*: push allowlist = <push-user> only, NO deploy keys, apply_to_admins
      (covers every pin/rollback branch named in vdhinfra gitrepository.yaml: runner/2026-11-05-fence-v4,
      cutover/wave1-ortho-tennis, teamregie/cluster-page; main is rule a)
  (c) tags "*": allowlist = <push-user> (a deploy key can never be on a tag allowlist)
"""
import datetime
import json
import os
import subprocess
import sys
import time

FORGE = "https://forge.bluejungle.net"
SSH_HOST = "forge-ssh.bluejungle.net"
ORG = "VDHICT"
USER = "admforgejo"
CONTROL = "VDHICT/ortho-sync"
B_RULES = ["runner/**", "teamregie/**", "cutover/**", "main-pre-*"]


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(*a):
    print(now(), *a, flush=True)


def kc(*args):
    return subprocess.run(["kubectl", "-n", "devtools", *args], capture_output=True, check=True).stdout.decode()


def sql(statement, write=False):
    pre = "" if write else "SET default_transaction_read_only=on; "
    return kc("exec", "forge-pg-1", "-c", "postgres", "--", "psql", "-U", "postgres", "-d", "forgejo", "-At", "-q",
              "-c", pre + statement).strip()


def lit(s):
    return "'" + s.replace("'", "''") + "'"


class Api:
    def __init__(self, tok):
        self._tok = tok

    def __call__(self, method, path, body=None):
        cfg = "url = \"%s/api/v1%s\"\nheader = \"Authorization: token %s\"\nrequest = %s\n" % (FORGE, path, self._tok, method)
        cmd = ["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-K", "-"]
        if body is not None:
            cfg += "header = \"Content-Type: application/json\"\n"
            cmd += ["--data-binary", json.dumps(body)]
        p = subprocess.run(cmd, input=cfg, capture_output=True, text=True)
        out, _, code = p.stdout.rpartition("\n")
        try:
            j = json.loads(out) if out.strip() else None
        except ValueError:
            j = None
        return int(code or 0), j


def git(args, env=None, cwd=None):
    p = subprocess.run(["git", *args], capture_output=True, text=True, env=env, cwd=cwd)
    lines = [l for l in (p.stdout + p.stderr).splitlines() if l.strip()]
    refusal = next((l for l in lines if any(w in l.lower() for w in ("denied", "protected", "rejected", "not allowed", "refus", "error", "fatal"))), lines[-1] if lines else "")
    return p.returncode, refusal


def rules(api, full, push_user):
    res = []
    a = {"rule_name": "main", "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [push_user],
         "push_whitelist_deploy_keys": True, "apply_to_admins": True}
    res.append(("a main",) + api("POST", "/repos/%s/branch_protections" % full, a))
    for r in B_RULES:
        b = {"rule_name": r, "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [push_user],
             "push_whitelist_deploy_keys": False, "apply_to_admins": True}
        res.append(("b " + r,) + api("POST", "/repos/%s/branch_protections" % full, b))
    res.append(("c tags *",) + api("POST", "/repos/%s/tag_protections" % full, {"name_pattern": "*", "whitelist_usernames": [push_user]}))
    for name, code, j in res:
        log("rule %-16s -> HTTP %s %s" % (name, code, (j or {}).get("message", "") if code >= 300 else "id=%s" % (j or {}).get("id", "")))
    return all(code in (200, 201) for _, code, _ in res)


def readback(full):
    o, r = full.lower().split("/")
    rid = sql("SELECT id FROM repository WHERE lower(owner_name)=%s AND lower_name=%s" % (lit(o), lit(r)))
    log("readback repo id %s protected_branch rows:" % rid)
    for row in sql("SELECT id, branch_name, can_push, enable_whitelist, whitelist_user_i_ds, whitelist_deploy_keys, "
                   "apply_to_admins FROM protected_branch WHERE repo_id=%s ORDER BY id" % rid).splitlines():
        log("  " + row)
    log("readback protected_tag rows:")
    for row in sql("SELECT id, name_pattern, allowlist_user_i_ds, allowlist_team_i_ds FROM protected_tag WHERE repo_id=%s ORDER BY id" % rid).splitlines():
        log("  " + row)
    return rid


def mint():
    name = "chg-2026-11-13-002-p1-%s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    tok = kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", USER, "--token-name", name, "--scopes", "write:repository,write:organization", "--raw").strip()
    log("minted %s token %s (write:repository,write:organization), value not shown" % (USER, name))
    return name, tok


def revoke(name, api):
    sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % lit(name), write=True)
    sql("DELETE FROM access_token WHERE name=%s" % lit(name), write=True)
    code, _ = api("GET", "/user")
    log("token rows left: %s; GET /user with the deleted token -> HTTP %s" % (sql("SELECT count(*) FROM access_token WHERE name=%s" % lit(name)), code))


def admin_env(scratch, tok):
    ap = os.path.join(scratch, "askpass-p1.sh")
    with open(ap, "w") as f:   # holds no secret: the token comes from the child's environment
        f.write('#!/bin/sh\ncase "$1" in Username*) echo %s;; *) printf \'%%s\\n\' "$P1_TOKEN";; esac\n' % USER)
    os.chmod(ap, 0o700)
    return dict(os.environ, GIT_ASKPASS=ap, GIT_TERMINAL_PROMPT="0", P1_TOKEN=tok), ap


def test(scratch, push_user):
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    repo = "atlas-p1-throwaway-%s" % ts
    full = "%s/%s" % (ORG, repo)
    keyf = os.path.join(scratch, "p1-throwaway-%s_ed25519" % ts)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "p1-throwaway", "-f", keyf], check=True)
    os.chmod(keyf, 0o600)
    name, tok = mint()
    api = Api(tok)
    env_admin, askpass = admin_env(scratch, tok)
    env_key = dict(os.environ, GIT_SSH_COMMAND="ssh -i %s -o IdentitiesOnly=yes -o IdentityAgent=none -o HostKeyAlias=%s "
                   "-o StrictHostKeyChecking=yes" % (keyf, SSH_HOST), GIT_TERMINAL_PROMPT="0")
    results = {}
    try:
        code, j = api("POST", "/orgs/%s/repos" % ORG, {"name": repo, "private": True, "auto_init": True, "default_branch": "main",
                                                        "description": "chg-2026-11-13-002 P1 throwaway; deleted after T1-T8"})
        log("create %s -> HTTP %s" % (full, code))
        if code != 201:
            raise SystemExit("throwaway repo not created")
        pub = open(keyf + ".pub").read().strip()
        code, j = api("POST", "/repos/%s/keys" % full, {"title": "p1-throwaway-write", "key": pub, "read_only": False})
        kid = (j or {}).get("id")
        log("deploy key (write) on throwaway -> HTTP %s id=%s" % (code, kid))
        code, _ = api("POST", "/repos/%s/branches" % full, {"new_branch_name": "runner/x", "old_ref_name": "main"})
        log("branch runner/x -> HTTP %s" % code)
        code, _ = api("POST", "/repos/%s/tags" % full, {"tag_name": "v0", "target": "main"})
        log("tag v0 -> HTTP %s" % code)
        if not rules(api, full, push_user):
            raise SystemExit("rules not applied on the throwaway")
        readback(full)
        time.sleep(3)
        wd = os.path.join(scratch, "p1-wd-%s" % ts)
        url_ssh = "git@%s:%s.git" % (SSH_HOST, full)
        url_https = "%s/%s.git" % (FORGE, full)
        subprocess.run(["git", "clone", "-q", url_ssh, wd], env=env_key, check=True, capture_output=True)
        def commit(msg):
            subprocess.run(["git", "-C", wd, "-c", "user.name=atlas-p1", "-c", "user.email=atlas-p1@invalid", "commit", "-q",
                            "--allow-empty", "-m", msg], check=True)
            return subprocess.run(["git", "-C", wd, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        head0 = subprocess.run(["git", "-C", wd, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        c1 = commit("T1 ff")
        results["T1 key ff push main (expect accepted)"] = git(["-C", wd, "push", url_ssh, "HEAD:refs/heads/main"], env_key)
        # T8: what the forge records for the deploy-key push
        o, r = full.lower().split("/")
        t8 = sql("SELECT b.pusher_id, u.name, left(b.commit_id,10) FROM branch b JOIN repository r ON r.id=b.repo_id "
                 "LEFT JOIN \"user\" u ON u.id=b.pusher_id WHERE lower(r.owner_name)=%s AND r.lower_name=%s AND b.name='main'" % (lit(o), lit(r)))
        t8a = sql("SELECT a.act_user_id, u.name, a.op_type, a.ref_name FROM action a JOIN repository r ON r.id=a.repo_id "
                  "LEFT JOIN \"user\" u ON u.id=a.act_user_id WHERE lower(r.owner_name)=%s AND r.lower_name=%s ORDER BY a.id DESC LIMIT 3" % (lit(o), lit(r)))
        t8k = sql("SELECT id, name, updated_unix>created_unix AS used FROM public_key WHERE id=(SELECT key_id FROM deploy_key WHERE id=%s)" % kid)
        results["T8 forge record of the key push"] = (0, "branch pusher(id,name,commit)=%s | action rows=%s | public_key(id,name,used)=%s" % (
            t8, t8a.replace("\n", " ; "), t8k))
        # T2 force push main
        subprocess.run(["git", "-C", wd, "reset", "-q", "--hard", head0], check=True)
        commit("T2 force")
        results["T2 key force push main (expect refused)"] = git(["-C", wd, "push", "--force", url_ssh, "HEAD:refs/heads/main"], env_key)
        results["T3 key delete main (expect refused)"] = git(["-C", wd, "push", url_ssh, ":refs/heads/main"], env_key)
        # T4 runner/x
        subprocess.run(["git", "-C", wd, "fetch", "-q", url_ssh, "refs/heads/runner/x"], env=env_key, check=True, capture_output=True)
        subprocess.run(["git", "-C", wd, "reset", "-q", "--hard", "FETCH_HEAD"], check=True)
        commit("T4 ff runner")
        results["T4a key ff push runner/x (expect refused)"] = git(["-C", wd, "push", url_ssh, "HEAD:refs/heads/runner/x"], env_key)
        tree = subprocess.run(["git", "-C", wd, "rev-parse", "HEAD^{tree}"], capture_output=True, text=True).stdout.strip()
        orphan = subprocess.run(["git", "-C", wd, "-c", "user.name=atlas-p1", "-c", "user.email=atlas-p1@invalid", "commit-tree", tree, "-m", "T4b orphan"],
                                capture_output=True, text=True).stdout.strip()
        results["T4b key force push runner/x (expect refused)"] = git(["-C", wd, "push", "--force", url_ssh, "%s:refs/heads/runner/x" % orphan], env_key)
        results["T4c key delete runner/x (expect refused)"] = git(["-C", wd, "push", url_ssh, ":refs/heads/runner/x"], env_key)
        # T5 tags
        results["T5a key create tag t1 (expect refused)"] = git(["-C", wd, "push", url_ssh, "HEAD:refs/tags/t1"], env_key)
        results["T5b key overwrite tag v0 (expect refused)"] = git(["-C", wd, "push", "--force", url_ssh, "HEAD:refs/tags/v0"], env_key)
        results["T5c key delete tag v0 (expect refused)"] = git(["-C", wd, "push", url_ssh, ":refs/tags/v0"], env_key)
        # T6 key against a control repo
        results["T6 key push --dry-run to %s (expect refused)" % CONTROL] = git(["-C", wd, "push", "--dry-run", "git@%s:%s.git" % (SSH_HOST, CONTROL), "HEAD:refs/heads/atlas-p1-probe"], env_key)
        # T7 admin (CLI token, site admin) force push main: apply_to_admins
        subprocess.run(["git", "-C", wd, "reset", "-q", "--hard", head0], check=True)
        commit("T7 admin force")
        results["T7 admforgejo token force push main (expect refused)"] = git(["-C", wd, "-c", "credential.helper=", "push", "--force", url_https, "HEAD:refs/heads/main"], env_admin)
        results["T7b admforgejo token ff push main (expect refused: not on allowlist, apply_to_admins)"] = (lambda: (
            subprocess.run(["git", "-C", wd, "reset", "-q", "--hard", c1], check=True), commit("T7b admin ff"),
            git(["-C", wd, "-c", "credential.helper=", "push", url_https, "HEAD:refs/heads/main"], env_admin))[2])()
        mainnow = sql("SELECT left(b.commit_id,10) FROM branch b JOIN repository r ON r.id=b.repo_id WHERE lower(r.owner_name)=%s AND r.lower_name=%s AND b.name='main'" % (lit(o), lit(r)))
        log("main on throwaway after all tests: %s (T1 commit %s)" % (mainnow, c1[:10]))
        log("RESULTS")
        expect_ok = {k for k in results if k.startswith("T1") or k.startswith("T8")}
        allpass = True
        for k, (rc, line) in results.items():
            passed = (rc == 0) if k in expect_ok else (rc != 0)
            allpass = allpass and passed
            log("  %s %-80s exit=%s | %s" % ("PASS" if passed else "FAIL", k, rc, line[:200]))
        allpass = allpass and mainnow == c1[:10]
        log("ALL T1-T8 %s" % ("PASS" if allpass else "FAIL"))
    finally:
        code, _ = api("DELETE", "/repos/%s" % full)
        log("delete throwaway %s -> HTTP %s" % (full, code))
        revoke(name, api)
        os.unlink(askpass)
    print("KEYFILE %s" % keyf)
    return 0 if allpass else 1


def apply(scratch, push_user):
    full = "VDHICT/cluster-wires"
    rid = sql("SELECT id FROM repository WHERE lower(owner_name)='vdhict' AND lower_name='cluster-wires'")
    pre = (sql("SELECT count(*) FROM protected_branch WHERE repo_id=%s" % rid), sql("SELECT count(*) FROM protected_tag WHERE repo_id=%s" % rid))
    log("before: protected_branch=%s protected_tag=%s" % pre)
    if pre != ("0", "0"):
        raise SystemExit("rules already exist; refusing to add duplicates")
    name, tok = mint()
    api = Api(tok)
    try:
        ok = rules(api, full, push_user)
    finally:
        revoke(name, api)
    readback(full)
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] not in ("test", "apply"):
        sys.exit(__doc__)
    sys.exit({"test": test, "apply": apply}[sys.argv[1]](sys.argv[2], sys.argv[3]))
