#!/usr/bin/env python3
"""Forge identities for the Mini (chg-2026-12-20-035, Heph, Argus look). Nothing secret is printed.

Usage: forge-identities.py <step> [--execute]     steps: escrow-read | pr-identity | escrow-api-token | enable-pulls | rollback-<name>
  escrow-read  restricted user pka-escrow-read: team escrow-read (read, code unit only, includes ALL repos) in
               VDHICT and mypka, plus read collaborator on mypka-bot/passkey-point-dotnet; its own ed25519 key in
               ~/.ssh/forge-escrow-read (0600). Sees every repo, can write none.
  pr-identity  restricted user pka-forge-pr: team pr-write (write, explicit repo list = the registry repos) in VDHICT;
               added to the push whitelist of the `**` rule on those repos only. The `main` rule is untouched, and a
               plain-name rule outranks a glob, so main stays whitelist-only. Own key ~/.ssh/forge-pr (0600) and a
               repo-restricted API token (write:repository, read:user) in ~/.config/pka-forge/pr-token (0600).
  escrow-api-token  read-only API token for pka-escrow-read (read:repository, read:organization) in
               ~/.config/pka-forge/escrow-token (0600): the nightly escrow job lists the repos it can see with it
               (tsk-2026-09-15-012; the 036 in the token name is a label slip, no change of that id). Refuses when the file exists. Rollback: delete the token row, remove the file.
  enable-pulls  turn the pull-request unit on for the registry repos that have it off (the forge-pr flow needs it;
               6 of 9 had it off, 2026-12-20, tsk-2026-09-15-012). Evidence: the before state per repo.
               Rollback: PATCH has_pull_requests=false on the repos listed in the evidence file.
Dry run (no --execute) only reads. Needs the forge-pg and forgejo pod via kubectl (hack/ops/lib/forge_admin_token).
"""
import json, os, pathlib, subprocess, sys
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import forge_admin_token as fat
CHG = "chg-2026-12-20-035"
EVID = HERE.parents[2] / "ops" / "evidence" / CHG
SSH = pathlib.Path.home() / ".ssh"
REG = json.load(open(HERE / "deploy-keys.json"))

def api(tok, m, p, b=None):
    code, text = fat.pod_api(tok, m, p, b)
    try:
        j = json.loads(text) if text.strip() else None
    except ValueError:
        j = None
    return code, j

def need(code, ok, what):
    print("%s -> HTTP %s" % (what, code))
    if code not in ok:
        sys.exit("FAILED at: %s" % what)

def keygen(path, comment):
    if path.exists() or pathlib.Path(str(path) + ".pub").exists():
        sys.exit("key file exists: %s" % path)
    old = os.umask(0o077)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)], check=True)
    os.umask(old)
    os.chmod(path, 0o600)
    return open(str(path) + ".pub").read().strip()

def make_user(tok, name, pubkey, title):
    pw = __import__("secrets").token_urlsafe(32)
    code, _ = api(tok, "POST", "/admin/users", {"username": name, "email": name + "@forge.invalid", "password": pw,
                  "must_change_password": False, "restricted": True, "visibility": "private", "send_notify": False})
    pw = None
    need(code, (201,), "create restricted user %s" % name)
    code, j = api(tok, "POST", "/admin/users/%s/keys" % name, {"title": title, "key": pubkey, "read_only": False})
    need(code, (201,), "add ssh key to %s" % name)
    return j["id"]

def make_team(tok, org, name, perm, units, all_repos):
    code, j = api(tok, "POST", "/orgs/%s/teams" % org, {"name": name, "description": "chg-2026-12-20-035",
                  "includes_all_repositories": all_repos, "permission": perm, "units_map": units,
                  "can_create_org_repo": False})
    need(code, (201,), "create team %s/%s" % (org, name))
    return j["id"]

def escrow(execute):
    pk = lambda: None
    print("repos by owner:", fat.sql("select owner_name, count(*) from repository group by 1").replace("\n", "; "))
    if not execute:
        print("dry run: would create user pka-escrow-read, teams escrow-read in vdhict and mypka, collaborator, key")
        return
    EVID.mkdir(parents=True, exist_ok=True)
    pub = keygen(SSH / "forge-escrow-read", "vdhmini01 escrow read (%s)" % CHG)
    with fat.temp_token(CHG + "-escrow", "write:admin,write:organization,write:repository", log=print) as tok:
        make_user(tok, "pka-escrow-read", pub, "vdhmini01 escrow read (%s)" % CHG)
        for org in ("vdhict", "mypka"):
            tid = make_team(tok, org, "escrow-read", "read", {"repo.code": "read"}, True)
            code, _ = api(tok, "PUT", "/teams/%d/members/pka-escrow-read" % tid)
            need(code, (204,), "add member to %s team" % org)
        code, _ = api(tok, "PUT", "/repos/mypka-bot/passkey-point-dotnet/collaborators/pka-escrow-read", {"permission": "read"})
        need(code, (204,), "read collaborator on mypka-bot/passkey-point-dotnet")
    fp = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", str(SSH / "forge-escrow-read")], capture_output=True, text=True).stdout.split()[1]
    print("fingerprint", fp)

def pr(execute):
    repos = [k["repo"] for k in REG["keys"] if k["repo"] != REG["control_repo"]]
    print("pr-write repos:", len(repos), repos)
    print(fat.sql("select r.owner_name||chr(47)||r.lower_name, pb.id, pb.whitelist_user_i_ds from protected_branch pb join repository r on r.id=pb.repo_id where pb.branch_name=$$**$$").replace("\n", "; "))
    if not execute:
        print("dry run")
        return
    EVID.mkdir(parents=True, exist_ok=True)
    rows = fat.sql("select pb.id, r.owner_name||chr(47)||r.lower_name, pb.branch_name, pb.whitelist_user_i_ds from protected_branch pb join repository r on r.id=pb.repo_id where lower(r.owner_name)||chr(47)||r.lower_name = any(string_to_array(lower($$%s$$), $$,$$)) order by 1" % ",".join(repos).replace("VDHICT", "VDHICT"))
    (EVID / "pr-identity-rules-before.tsv").write_text(rows + "\n")
    pub = keygen(SSH / "forge-pr", "vdhmini01 forge-pr (%s)" % CHG)
    with fat.temp_token(CHG + "-pr", "write:admin,write:organization,write:repository", log=print) as tok:
        make_user(tok, "pka-forge-pr", pub, "vdhmini01 forge-pr (%s)" % CHG)
        tid = make_team(tok, "vdhict", "pr-write", "write", {"repo.code": "write", "repo.pulls": "write", "repo.issues": "read"}, False)
        code, _ = api(tok, "PUT", "/teams/%d/members/pka-forge-pr" % tid)
        need(code, (204,), "add member")
        for r in repos:
            code, _ = api(tok, "PUT", "/teams/%d/repos/%s" % (tid, r))
            need(code, (204,), "team repo %s" % r)
    uid = fat.sql("select id from \"user\" where lower_name=$$pka-forge-pr$$")
    n = fat.sql("update protected_branch pb set whitelist_user_i_ds = (replace(pb.whitelist_user_i_ds, $$]$$, $$,%s]$$)) from repository r where r.id=pb.repo_id and pb.branch_name=$$**$$ and pb.whitelist_user_i_ds like $$[%%$$ and lower(r.owner_name)||chr(47)||r.lower_name = any(string_to_array(lower($$%s$$), $$,$$)) returning pb.id" % (uid, ",".join(repos)), write=True)
    print("whitelist updated on rule ids:", n.replace("\n", ","))
    # token: restricted to the repo list
    name = "forge-pr-" + CHG
    tokv = fat.mint("pka-forge-pr", "write:repository,read:user", name)
    for r in repos:
        o, rp = r.split("/", 1)
        fat.restrict_to_repo(name, "pka-forge-pr", o, rp)
    d = pathlib.Path.home() / ".config" / "pka-forge"
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    old = os.umask(0o077)
    open(d / "pr-token", "w").write(tokv + "\n")
    os.umask(old)
    os.chmod(d / "pr-token", 0o600)
    tokv = None
    print("token stored (mode 600), restricted to %d repos" % len(repos))

def escrow_api_token(ex):
    """Mint the read-only listing token for pka-escrow-read. The value goes only into the mode-600 file."""
    name = "forge-escrow-" + "chg-2026-12-20-036"
    d = pathlib.Path.home() / ".config" / "pka-forge"
    target = d / "escrow-token"
    if target.exists():
        sys.exit("token file exists: %s (delete the file and the token row first)" % target)
    if not ex:
        print("dry run: would mint %s (read:repository,read:organization) for pka-escrow-read into %s" % (name, target))
        return
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    tokv = fat.mint("pka-escrow-read", "read:repository,read:organization", name)
    old = os.umask(0o077)
    open(target, "w").write(tokv + "\n")
    os.umask(old)
    os.chmod(target, 0o600)
    tokv = None
    print("token %s stored (mode 600) at %s" % (name, target))


def enable_pulls(ex):
    """Pull requests on for every registry repo that has them off. Branch protection is untouched."""
    todo = []
    with fat.temp_token("tsk-2026-09-15-012-pulls", "write:repository", log=print) as tok:
        for k in REG["keys"]:
            code, text = fat.pod_api(tok, "GET", "/repos/" + k["repo"])
            if code != 200:
                sys.exit("cannot read %s: HTTP %s" % (k["repo"], code))
            has = json.loads(text).get("has_pull_requests")
            print("%s has_pull_requests=%s" % (k["repo"], has))
            if not has:
                todo.append(k["repo"])
        if not ex:
            print("dry run: would enable pull requests on %d repos: %s" % (len(todo), ",".join(todo)))
            return
        EVID.mkdir(parents=True, exist_ok=True)
        (EVID / "pulls-off-before.txt").write_text("\n".join(todo) + "\n")
        for r in todo:
            code, _ = fat.pod_api(tok, "PATCH", "/repos/" + r, {"has_pull_requests": True})
            need(code, (200,), "enable pull requests on %s" % r)


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    ex = "--execute" in sys.argv
    {"escrow-read": escrow, "pr-identity": pr, "escrow-api-token": escrow_api_token, "enable-pulls": enable_pulls}.get(step, lambda e: sys.exit(__doc__))(ex)
