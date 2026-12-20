#!/usr/bin/env python3
"""Close `main` on a forge repo to deploy keys only (tsk-2026-12-20-511, from chg-2026-12-21-006 / tsk-510).

A repo with a registered write deploy key (deploy-keys.json, status active) gets a `main` branch rule whose push
allowlist holds NO users: only the repo's deploy key can write main, force push and deletion are refused for all, admins
included. sheijden and admforgejo go through a PR or a side branch. The change is always read back.

Usage: forge_main_lock.py lock <owner/repo>...      lock (only repos with an active registry key; others refused)
       forge_main_lock.py undo <owner/repo>...      PATCH the prior user allowlist back (state file, mode 600)
       forge_main_lock.py check [<owner/repo>...]   read only: rule + sheijden user_can_push, default all registry repos
       forge_main_lock.py selftest                  throwaway repo: lock, readback, key push ok, sheijden refused, delete

Library: lock_main(repo, admin_tok, sheijden_tok) for create-deploy-key.py (the registration flow calls it after the key
is active). Tokens: short-lived (forge_admin_token.temp_token), value never printed, deleted by SQL, proven dead (401).
"""
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import forge_admin_token as fat  # noqa: E402

REG = HERE / "deploy-keys.json"
STATE = pathlib.Path(os.environ.get("FORGE_MAIN_LOCK_STATE", os.path.expanduser("~/.local/state/tsk-510-prior.json")))
LOCK_FIELDS = {"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [],
               "push_whitelist_deploy_keys": True}
ADMIN_SCOPES = "write:repository,write:organization"
SHEIJDEN = "sheijden"


class LockError(RuntimeError):
    pass


def log(msg):
    print(msg, flush=True)


def registry_repos(reg=None):
    reg = reg or json.load(open(REG))
    return [k["repo"] for k in reg["keys"] if k.get("status") == "active"]


def has_write_key(repo):
    """True when the forge DB holds a write-mode deploy key for the repo (not only the registry: the DB is the fact)."""
    n = fat.sql("SELECT count(*) FROM deploy_key dk JOIN repository r ON r.id=dk.repo_id "
                "WHERE lower(r.owner_name)||'/'||r.lower_name=%s AND dk.mode>=2" % fat.lit(repo.lower()))
    return int(n or 0) > 0


def _save_prior(repo, users):
    prior = json.loads(STATE.read_text()) if STATE.exists() else {}
    if repo not in prior:  # first snapshot wins: it is the state before any lock
        prior[repo] = users
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(prior, f)
        os.replace(tmp, STATE)
        os.chmod(STATE, 0o600)


def _api(tok, method, path, body=None):
    code, text = fat.pod_api(tok, method, path, body)
    try:
        return code, json.loads(text) if text.strip() else None
    except ValueError:
        return code, None


def sheijden_can_push(sheijden_tok, repo):
    code, j = _api(sheijden_tok, "GET", "/repos/%s/branches/main" % repo)
    return (j or {}).get("user_can_push") if code == 200 else "HTTP%s" % code


def lock_main(repo, admin_tok, sheijden_tok, require_key=True):
    """Close main to deploy keys only on `repo`, read back. Returns a result dict; raises LockError on a failed check."""
    if require_key and not has_write_key(repo):
        raise LockError("%s has no write deploy key: refusing to lock main (would cut every writer off)" % repo)
    code, rule = _api(admin_tok, "GET", "/repos/%s/branch_protections/main" % repo)
    if code == 200:
        _save_prior(repo, rule.get("push_whitelist_usernames") or [])
        code, _ = _api(admin_tok, "PATCH", "/repos/%s/branch_protections/main" % repo, dict(LOCK_FIELDS))
        want = 200
    elif code == 404:
        _save_prior(repo, None)  # no rule before: undo deletes the rule
        body = dict(LOCK_FIELDS, rule_name="main", apply_to_admins=True)
        code, _ = _api(admin_tok, "POST", "/repos/%s/branch_protections" % repo, body)
        want = 201
    else:
        raise LockError("%s: GET main rule -> HTTP %s" % (repo, code))
    if code != want:
        raise LockError("%s: write rule -> HTTP %s (expected %s)" % (repo, code, want))
    code, j = _api(admin_tok, "GET", "/repos/%s/branch_protections/main" % repo)
    row = fat.sql("SELECT whitelist_user_i_ds||'|'||whitelist_deploy_keys||'|'||enable_whitelist FROM protected_branch p "
                  "JOIN repository x ON x.id=p.repo_id WHERE lower(x.owner_name)||'/'||x.lower_name=%s AND p.branch_name='main'"
                  % fat.lit(repo.lower()))
    can = sheijden_can_push(sheijden_tok, repo)
    res = {"repo": repo, "rule_users": (j or {}).get("push_whitelist_usernames"),
           "deploy_keys": (j or {}).get("push_whitelist_deploy_keys"), "sql": row, "sheijden_user_can_push": can}
    if code != 200 or res["rule_users"] != [] or res["deploy_keys"] is not True or can is not False:
        raise LockError("READBACK failed for %s: %s" % (repo, json.dumps(res)))
    return res


def undo_main(repo, admin_tok):
    prior = json.loads(STATE.read_text())
    if repo not in prior:
        raise LockError("%s not in state file %s" % (repo, STATE))
    users = prior[repo]
    if users is None:
        code, _ = _api(admin_tok, "DELETE", "/repos/%s/branch_protections/main" % repo)
        want = 204
    else:
        code, _ = _api(admin_tok, "PATCH", "/repos/%s/branch_protections/main" % repo,
                       {"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": users})
        want = 200
    if code != want:
        raise LockError("%s: undo -> HTTP %s" % (repo, code))
    return users


def _two_tokens(purpose, fn):
    with fat.temp_token(purpose, ADMIN_SCOPES, log=log) as at:
        with fat.temp_token(purpose, "read:repository", username=SHEIJDEN, log=log) as st:
            return fn(at, st)


def cmd_lock(repos):
    ok = True
    def run(at, st):
        nonlocal ok
        for r in repos:
            try:
                log("LOCKED %s" % json.dumps(lock_main(r, at, st)))
            except LockError as e:
                ok = False
                log("REFUSED/FAILED %s" % e)
    _two_tokens("main-lock", run)
    return 0 if ok else 1


def cmd_undo(repos):
    ok = True
    with fat.temp_token("main-unlock", ADMIN_SCOPES, log=log) as at:
        for r in repos:
            try:
                log("UNDONE %s -> users %s" % (r, undo_main(r, at)))
            except LockError as e:
                ok = False
                log("FAILED %s" % e)
    return 0 if ok else 1


def cmd_check(repos):
    repos = repos or registry_repos()
    def run(at, st):
        for r in repos:
            code, j = _api(at, "GET", "/repos/%s/branch_protections/main" % r)
            log("%s rule HTTP %s users=%s deploy_keys=%s sheijden_can_push=%s" % (
                r, code, (j or {}).get("push_whitelist_usernames"), (j or {}).get("push_whitelist_deploy_keys"),
                sheijden_can_push(st, r)))
    _two_tokens("main-check", run)
    return 0


def cmd_selftest():
    import datetime
    import shutil
    import subprocess
    import tempfile
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    name = "heph-mainlock-throwaway-%s" % ts
    full = "VDHICT/" + name
    scratch = tempfile.mkdtemp(prefix="mainlock-")
    os.chmod(scratch, 0o700)
    ok = True
    global STATE
    STATE = pathlib.Path(scratch) / "state.json"  # the selftest never touches the real prior file
    def step(label, cond):
        nonlocal ok
        ok = ok and bool(cond)
        log("%s %s" % ("PASS" if cond else "FAIL", label))
    created = False
    try:
        with fat.temp_token("main-lock-selftest", ADMIN_SCOPES, log=log) as at, \
             fat.temp_token("main-lock-selftest", "read:repository,write:repository", username=SHEIJDEN, log=log) as st:
            code, _ = _api(at, "POST", "/orgs/VDHICT/repos", {"name": name, "private": True, "auto_init": True,
                                                              "default_branch": "main", "description": "tsk-511 throwaway"})
            created = code == 201
            step("create throwaway (HTTP %s)" % code, created)
            code, _ = _api(at, "POST", "/repos/%s/branch_protections" % full, {
                "rule_name": "main", "enable_push": True, "enable_push_whitelist": True,
                "push_whitelist_usernames": [SHEIJDEN, "admforgejo"], "push_whitelist_deploy_keys": True, "apply_to_admins": True})
            step("old-shape rule (HTTP %s)" % code, code == 201)
            step("sheijden can push before lock", sheijden_can_push(st, full) is True)
            try:
                lock_main(full, at, st)
                step("lock refused without a deploy key", False)
            except LockError as e:
                step("lock refused without a deploy key", "no write deploy key" in str(e))
            kf = os.path.join(scratch, "dk")
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", kf, "-C", "tsk-511-throwaway"], check=True)
            code, _ = _api(at, "POST", "/repos/%s/keys" % full, {"title": "tsk-511-throwaway", "key": open(kf + ".pub").read().strip(), "read_only": False})
            step("deploy key added (HTTP %s)" % code, code == 201)
            res = lock_main(full, at, st)
            step("lock + readback %s" % json.dumps(res), res["sheijden_user_can_push"] is False)
            # real pushes
            url = "https://forge.bluejungle.net/%s.git" % full
            wd = os.path.join(scratch, "wd")
            ap = os.path.join(scratch, "askpass.sh")
            with open(ap, "w") as f:
                f.write('#!/bin/sh\ncase "$1" in Username*) echo sheijden;; *) printf \'%s\\n\' "$TK";; esac\n')
            os.chmod(ap, 0o700)
            # the token is handed to git through the env of the child only
            env_s = dict(os.environ, GIT_ASKPASS=ap, GIT_TERMINAL_PROMPT="0", TK=st)
            ssh = "ssh -i %s -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=%s" % (kf, HERE / "known_hosts")
            env_k = dict(os.environ, GIT_SSH_COMMAND=ssh)
            def git(args, env):
                p = subprocess.run(["git"] + args, env=env, capture_output=True, text=True)
                return p.returncode
            step("clone", git(["clone", "-q", url, wd], env_s) == 0)
            subprocess.run(["git", "-C", wd, "-c", "user.name=heph", "-c", "user.email=heph@invalid", "commit", "-q", "--allow-empty", "-m", "T"], check=True)
            surl = "ssh://git@forge-ssh.bluejungle.net/%s.git" % full
            step("T1 sheijden token push main refused", git(["-C", wd, "push", url, "HEAD:refs/heads/main"], env_s) != 0)
            step("T2 sheijden push side branch accepted", git(["-C", wd, "push", url, "HEAD:refs/heads/side"], env_s) == 0)
            step("T3 deploy key push main accepted", git(["-C", wd, "push", surl, "HEAD:refs/heads/main"], env_k) == 0)
            step("undo restores the allowlist", undo_main(full, at) == [SHEIJDEN, "admforgejo"] and sheijden_can_push(st, full) is True)
    finally:
        if created:
            try:
                with fat.temp_token("main-lock-selftest-del", ADMIN_SCOPES, log=log) as at2:
                    code, _ = _api(at2, "DELETE", "/repos/%s" % full)
                    log("throwaway deleted -> HTTP %s" % code)
                    ok = ok and code == 204
            except Exception as e:  # noqa: BLE001
                ok = False
                log("DELETE FAILED, remove %s by hand: %s" % (full, type(e).__name__))
        shutil.rmtree(scratch, ignore_errors=True)
    log("SELFTEST %s" % ("OK" if ok else "FAIL"))
    return 0 if ok else 1


def main(argv):
    if not argv:
        sys.exit(__doc__)
    cmd, args = argv[0], argv[1:]
    if cmd == "lock" and args:
        return cmd_lock(args)
    if cmd == "undo" and args:
        return cmd_undo(args)
    if cmd == "check":
        return cmd_check(args)
    if cmd == "selftest":
        return cmd_selftest()
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
