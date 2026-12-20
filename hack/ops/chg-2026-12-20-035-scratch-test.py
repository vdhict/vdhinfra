import sys, json, os, subprocess, tempfile, shutil, pathlib
ROOT = "/Users/sheijden/.team-work/2026-12-20-forge-read"
sys.path.insert(0, ROOT + "/hack/ops/lib")
import forge_admin_token as fat
REG = json.load(open(ROOT + "/hack/ops/forge-push/deploy-keys.json"))
H = REG["forge_ssh_host"]
KH = ROOT + "/hack/ops/forge-push/known_hosts"
NAME = "zz-scratch-chg-2026-12-20-035"
def ssh_env(key):
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND="ssh -F none -i %s -o IdentitiesOnly=yes -o IdentityAgent=none -o UserKnownHostsFile=%s -o StrictHostKeyChecking=yes -o HostKeyAlias=%s -o BatchMode=yes" % (key, KH, H))
def git(args, cwd, key):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x"] + args, cwd=cwd, env=ssh_env(key), capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).replace("\n", " ")[:170]
url = "ssh://git@%s:22/VDHICT/%s.git" % (H, NAME)
mode = sys.argv[1]
if mode == "setup":
    with fat.temp_token("chg-2026-12-20-035-scratch", "write:admin,write:organization,write:repository", log=print) as tok:
        c, t = fat.pod_api(tok, "POST", "/orgs/vdhict/repos", {"name": NAME, "private": True, "auto_init": True, "default_branch": "main", "description": "scratch test chg-2026-12-20-035, delete after"})
        print("create scratch repo ->", c)
        rid = fat.sql("select id from repository where lower_name=%s" % fat.lit(NAME))
        src = fat.sql("select id from repository where lower_name=$$gezin-dashboard$$")
        cols = [x for x in fat.sql("select column_name from information_schema.columns where table_name=$$protected_branch$$ and column_name not in ($$id$$,$$repo_id$$) order by ordinal_position").split("\n")]
        cl = ",".join(cols)
        fat.sql("insert into protected_branch (repo_id,%s) select %s,%s from protected_branch where repo_id=%s" % (cl, rid, cl, src), write=True)
        uid = fat.sql("select id from \"user\" where lower_name=$$pka-forge-pr$$")
        fat.sql("update protected_branch set whitelist_user_i_ds=replace(whitelist_user_i_ds,$$]$$,$$,%s]$$) where repo_id=%s and branch_name=$$**$$" % (uid, rid), write=True)
        tid = fat.sql("select t.id from team t where t.lower_name=$$pr-write$$")
        c, _ = fat.pod_api(tok, "PUT", "/teams/%s/repos/VDHICT/%s" % (tid, NAME)); print("team repo ->", c)
        print(fat.sql("select branch_name, whitelist_user_i_ds from protected_branch where repo_id=%s order by 1" % rid).replace("\n", "; "))
elif mode == "test":
    d = tempfile.mkdtemp()
    for who, key in (("escrow", "~/.ssh/forge-escrow-read"), ("pr", "~/.ssh/forge-pr")):
        key = os.path.expanduser(key); w = d + "/" + who
        print(who, "clone", git(["clone", "-q", url, w], d, key)[0])
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "--allow-empty", "-m", "t " + who], cwd=w)
        print(who, "push branch feat/%s:" % who, git(["push", "origin", "HEAD:refs/heads/feat/" + who], w, key))
        print(who, "push main:", git(["push", "origin", "HEAD:refs/heads/main"], w, key))
    # API as pr identity
    tok = open(os.path.expanduser("~/.config/pka-forge/pr-token")).read().strip()
    c, t = fat.pod_api(tok, "POST", "/repos/VDHICT/%s/pulls" % NAME, {"title": "scratch pr", "head": "feat/pr", "base": "main"})
    print("pr create ->", c); n = json.loads(t).get("number") if c == 201 else None
    if n:
        c, t = fat.pod_api(tok, "POST", "/repos/VDHICT/%s/pulls/%d/merge" % (NAME, n), {"Do": "squash"}); print("pr merge by pr identity ->", c, t[:120].replace("\n"," "))
    c, t = fat.pod_api(tok, "GET", "/repos/VDHICT/ortho-sync"); print("api read outside token scope (ortho-sync) ->", c)
    c, t = fat.pod_api(tok, "GET", "/user"); print("GET /user ->", c)
    tok = None
    shutil.rmtree(d)
elif mode == "cleanup":
    with fat.temp_token("chg-2026-12-20-035-scratch", "write:admin,write:organization,write:repository", log=print) as tok:
        c, _ = fat.pod_api(tok, "DELETE", "/repos/VDHICT/%s" % NAME); print("delete scratch ->", c)
    print("rules left:", fat.sql("select count(*) from protected_branch pb join repository r on r.id=pb.repo_id where r.lower_name=%s" % fat.lit(NAME)), "repo rows:", fat.sql("select count(*) from repository where lower_name=%s" % fat.lit(NAME)))
if mode == "tokenadd":
    fat.restrict_to_repo("forge-pr-chg-2026-12-20-035", "pka-forge-pr", "VDHICT", NAME); print("scratch added to token")
elif mode == "pr":
    tok = open(os.path.expanduser("~/.config/pka-forge/pr-token")).read().strip()
    c, t = fat.pod_api(tok, "POST", "/repos/VDHICT/%s/pulls" % NAME, {"title": "scratch pr", "head": "feat/pr", "base": "main"})
    print("pr create ->", c); n = json.loads(t).get("number") if c == 201 else None
    if n:
        c, t = fat.pod_api(tok, "POST", "/repos/VDHICT/%s/pulls/%d/merge" % (NAME, n), {"Do": "squash"}); print("pr merge by pr identity ->", c, t[:140].replace("\n"," "))
        c, t = fat.pod_api(tok, "POST", "/repos/VDHICT/%s/pulls/%d/merge" % (NAME, n), {"Do": "merge"}); print("pr merge (merge commit) ->", c)
    tok = None
elif mode == "tokenrm":
    print(fat.sql("delete from access_token_resource_repo where repo_id=(select id from repository where lower_name=%s) returning 1" % fat.lit(NAME), write=True) or "none", "rows removed")
