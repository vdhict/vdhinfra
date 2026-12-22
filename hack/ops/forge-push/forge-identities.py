#!/usr/bin/env python3
"""Forge identities for the Mini (chg-2026-12-20-035, Heph, Argus look). Nothing secret is printed.

Usage: forge-identities.py <step> [--execute]     steps: escrow-read | pr-identity | escrow-api-token | enable-pulls | pr-identity-sync [--chg=<id>] | merge-lock [--repos=a/b,c/d] [--chg=<id>] | rollback-<name>
  escrow-read  restricted user pka-escrow-read: team escrow-read (read, code unit only, includes ALL repos) in
               VDHICT and mypka, plus read collaborator on VDHICT/passkey-point-dotnet; its own ed25519 key in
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
  pr-identity-sync  idempotent follow-up of pr-identity for registry repos added later (tsk-2026-12-22-102: forge-ci
               gave 404 on passkey-point-dotnet, docx-render, local-bench). Per registry repo except control_repo:
               add to team vdhict/pr-write if missing; add pka-forge-pr to the `**` rule push whitelist where missing
               (the `main` rule is never touched); add the repo restriction to the EXISTING token forge-pr-chg-2026-12-20-035
               (no new token). Dry run prints the diff. A repo
               without an exact `main` rule (push whitelist-only, pka-forge-pr and team pr-write not on it) is skipped
               with "SKIP no main protection". --execute: JSON-aware, compare-and-set whitelist edits, fails closed on
               malformed data or readback mismatch; evidence and an executable rollback-pr-identity-sync.sh are written
               BEFORE each mutation to ops/evidence/<chg>-<UTC stamp>/ (unique per run, never overwritten).
               Steps rollback-team <tid> <repo>, rollback-rule <rid> <uid>, rollback-token <repo>, rollback-pulls <repo> are idempotent.
               The step also turns the pull-request unit on for registry repos that have it off (tsk-2026-12-22-102: forge-pr 404).
  merge-lock   (tsk-2026-12-22-103) merge whitelist ON and EMPTY on the exact `main` rule, so pka-forge-pr cannot merge a PR
               through the API (0 approvals and no checks are required today). forge-land pushes with the deploy key and is
               unaffected. A repo without a main rule is skipped (never created), as is one whose main push whitelist holds
               pka-forge-pr or team pr-write. Dry run (default) reads only; --execute writes the full rule to a mode-600
               snapshot and a rollback line BEFORE each repo, PATCHes only the merge fields, reads back (and that no push
               field changed), stops at the first failure. Evidence: ~/.local/state/pka-forge-evidence/<chg>-merge-lock-<stamp>/
               (rollback-merge-lock.sh). Rollback: rollback-merge-lock <repo> <snapshot> restores the saved fields.
               Canary first: --repos=VDHICT/print3d-mini.
Dry run (no --execute) only reads. Needs the forge-pg and forgejo pod via kubectl (hack/ops/lib/forge_admin_token).
"""
import contextlib, json, os, pathlib, shlex, subprocess, sys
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
        code, _ = api(tok, "PUT", "/repos/VDHICT/passkey-point-dotnet/collaborators/pka-escrow-read", {"permission": "read"})
        need(code, (204,), "read collaborator on VDHICT/passkey-point-dotnet")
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

PR_TOKEN = "forge-pr-chg-2026-12-20-035"
PR_USER = "pka-forge-pr"


def parse_wl(s):
    """Whitelist column -> list of int ids. Empty / `null` is an empty list. Anything else that is not a JSON list of
    ints raises ValueError (callers fail closed)."""
    if s is None or not s.strip() or s.strip() == "null":
        return []
    v = json.loads(s)
    if not isinstance(v, list) or any(isinstance(i, bool) or not isinstance(i, int) for i in v):
        raise ValueError("whitelist is not a list of ints")
    return v


def wl_add(s, uid):
    ids = parse_wl(s)
    if int(uid) not in ids:
        ids.append(int(uid))
    return json.dumps(ids, separators=(",", ":"))


def wl_remove(s, uid):
    return json.dumps([i for i in parse_wl(s) if i != int(uid)], separators=(",", ":"))


def main_is_safe(row, uid, tid):
    """row: (can_push, enable_whitelist, user_whitelist, team_whitelist) of the exact `main` rule, or None.
    Safe = the rule exists, push is whitelist-only, and neither pka-forge-pr nor team pr-write may push. (The forge's
    main rules require no approvals or status checks today, measured 2026-12-22; the protection that holds is the
    push whitelist, which is what the original pr-identity step relied on.)"""
    if row is None:
        return False
    can_push, enable_wl, uwl, twl = row
    if enable_wl not in ("t", True):
        return False
    try:
        return int(uid) not in parse_wl(uwl) and int(tid) not in parse_wl(twl)
    except ValueError:
        return False


def plan_sync(repos, team_repos, rules, uid, tok_repos, main_rules, tid):
    """Pure diff. repos: registry repos (any case). team_repos / tok_repos: sets of lowercase owner/repo.
    rules: {lowercase owner/repo: (rule_id, whitelist_json_string)} for the `**` rule.
    main_rules: {lowercase owner/repo: (can_push, enable_whitelist, user_wl, team_wl)} of the exact `main` rule.
    A repo without a safe main rule is skipped entirely (skip_main): nothing is granted there."""
    want = [r.lower() for r in repos]
    skip_main = [r for r in want if not main_is_safe(main_rules.get(r), uid, tid)]
    want = [r for r in want if r not in skip_main]
    add_team = [r for r in want if r not in team_repos]
    add_tok = [r for r in want if r not in tok_repos]
    add_rule, no_rule, malformed = [], [], []
    for r in want:
        if r not in rules:
            no_rule.append(r)
            continue
        rid, wl = rules[r]
        try:
            ids = parse_wl(wl)
        except ValueError:
            malformed.append(r)
            continue
        if int(uid) not in ids:
            add_rule.append((r, rid))
    return {"team": add_team, "rule": add_rule, "token": add_tok, "no_rule": no_rule,
            "skip_main": skip_main, "malformed": malformed}


def split_rows(out, n, what):
    """Split a psql result into n-column rows. A row with another column count (e.g. a value containing the delimiter)
    is never skipped: fail closed, nothing further is mutated."""
    rows = []
    for line in out.split("\n"):
        if not line:
            continue
        parts = line.split("|")
        if len(parts) != n:
            sys.exit("FAILED: malformed %s row (%d columns, expected %d), failing closed" % (what, len(parts), n))
        rows.append(parts)
    return rows


def read_sync_state(repos):
    uid = fat.sql("select id from \"user\" where lower_name=%s" % fat.lit(PR_USER))
    tid = fat.sql("select t.id from team t join \"user\" o on o.id=t.org_id where t.lower_name=$$pr-write$$ and o.lower_name=$$vdhict$$")
    if not uid or not tid:
        sys.exit("pr-identity has not run: no user or no team pr-write")
    rows = lambda q: {x for x in fat.sql(q).split("\n") if x}
    team_repos = rows("select lower(r.owner_name)||chr(47)||r.lower_name from team_repo tr join repository r on r.id=tr.repo_id where tr.team_id=%s" % tid)
    tok_repos = rows("select lower(r.owner_name)||chr(47)||r.lower_name from access_token_resource_repo a join access_token t on t.id=a.token_id "
                     "join repository r on r.id=a.repo_id where t.name=%s and t.uid=%s" % (fat.lit(PR_TOKEN), uid))
    rules = {}
    for parts in split_rows(fat.sql("select lower(r.owner_name)||chr(47)||r.lower_name, pb.id, pb.whitelist_user_i_ds from protected_branch pb join repository r on r.id=pb.repo_id where pb.branch_name=$$**$$"), 3, "`**` rule"):
        rules[parts[0]] = (parts[1], parts[2])
    main_rules = read_main_rules()
    if not fat.token_id(PR_TOKEN, PR_USER):
        sys.exit("token %s not found: not minting a new one" % PR_TOKEN)
    return uid, tid, team_repos, tok_repos, rules, main_rules


def read_main_rules():
    out = {}
    for parts in split_rows(fat.sql("select lower(r.owner_name)||chr(47)||r.lower_name, pb.can_push, pb.enable_whitelist, pb.whitelist_user_i_ds, pb.whitelist_team_i_ds from protected_branch pb join repository r on r.id=pb.repo_id where pb.branch_name=$$main$$"), 5, "`main` rule"):
        out[parts[0]] = (parts[1], parts[2], parts[3], parts[4])
    return out


def fmt_plan(plan):
    return ("team pr-write +%d %s; `**` whitelist +%d %s; token restriction +%d %s; no `**` rule (skipped) %s; "
            "malformed `**` whitelist %s; SKIP no main protection %s"
            % (len(plan["team"]), plan["team"], len(plan["rule"]), [r for r, _ in plan["rule"]], len(plan["token"]),
               plan["token"], plan["no_rule"], plan["malformed"], plan["skip_main"]))


def set_rule_wl(rid, new_fn):
    """JSON-aware, compare-and-set update of the `**` rule whitelist. Fails closed (SystemExit) on malformed data or
    when the row changed under us. Returns (old, new)."""
    cur = fat.sql("select whitelist_user_i_ds from protected_branch where id=%d and branch_name=$$**$$" % int(rid))
    try:
        new = new_fn(cur)
    except ValueError:
        sys.exit("FAILED: malformed whitelist on rule %s, nothing written" % rid)
    if new == cur:
        return cur, new
    n = fat.sql("update protected_branch set whitelist_user_i_ds=%s where id=%d and branch_name=$$**$$ and whitelist_user_i_ds is not distinct from %s returning id"
                % (fat.lit(new), int(rid), fat.lit(cur)), write=True)
    if n.strip() != str(int(rid)):
        sys.exit("FAILED: rule %s changed during update, nothing more is written" % rid)
    back = fat.sql("select whitelist_user_i_ds from protected_branch where id=%d" % int(rid))
    if back != new:
        sys.exit("FAILED: readback mismatch on rule %s" % rid)
    return cur, new


class Journal:
    """Evidence dir, unique per run, never overwritten. Reversal line is on disk BEFORE its mutation."""
    def __init__(self, chg, now=None):
        stamp = (now or __import__("datetime").datetime.now(__import__("datetime").timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
        self.dir = HERE.parents[2] / "ops" / "evidence" / ("%s-%s" % (chg, stamp))
        self.dir.mkdir(parents=True, exist_ok=False)
        self.rb = self.dir / "rollback-pr-identity-sync.sh"
        self._append(self.rb, "#!/bin/sh\n# rollback pr-identity-sync %s: undoes what that run did (idempotent, run on the Mini)\nset -e\n" % chg)
        os.chmod(self.rb, 0o755)

    @staticmethod
    def _append(path, text):
        with open(path, "a") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())

    def note(self, name, text):
        self._append(self.dir / name, text if text.endswith("\n") else text + "\n")

    def reversal(self, step, *args):
        cmd = "python3 -I %s %s %s" % (shlex.quote(str(HERE / "forge-identities.py")), step, " ".join(shlex.quote(str(a)) for a in args))
        self._append(self.rb, cmd.strip() + "\n")
        self.note("journal.log", "reversal written: %s %s" % (step, " ".join(str(a) for a in args)))


def pulls_off(tok, repos):
    """Registry repos (any case) whose pull-request unit is off. Read only; fails closed when a repo cannot be read."""
    off = []
    for r in repos:
        code, text = fat.pod_api(tok, "GET", "/repos/" + r)
        if code != 200:
            sys.exit("FAILED: cannot read %s (HTTP %s), failing closed" % (r, code))
        try:
            has = json.loads(text).get("has_pull_requests")
        except ValueError:
            sys.exit("FAILED: malformed repo answer for %s, failing closed" % r)
        if has is not True:
            off.append(r.lower())
    return off


def pulls_off_sql(repos):
    """Like pulls_off but straight from the database, so a dry run mints no token. Unit type 3 = pull requests.
    Fails closed when a registry repo is not in the database."""
    allr = {x for x in fat.sql("select lower(r.owner_name)||chr(47)||r.lower_name from repository r").split("\n") if x}
    on = {x for x in fat.sql("select lower(r.owner_name)||chr(47)||r.lower_name from repository r join repo_unit u on u.repo_id=r.id and u.type=3").split("\n") if x}
    missing = [r for r in repos if r.lower() not in allr]
    if missing:
        sys.exit("FAILED: repo not in the forge database %s, failing closed" % missing)
    return sorted(r.lower() for r in repos if r.lower() not in on)


def enable_pulls_on(tok, repos, journal=None):
    """PATCH has_pull_requests=true per repo, rollback line first, readback after. Idempotent (caller passes only the off ones)."""
    for r in repos:
        if journal:
            journal.reversal("rollback-pulls", r)
            journal.note("journal.log", "pull requests on %s" % r)
        code, _ = api(tok, "PATCH", "/repos/" + r, {"has_pull_requests": True})
        need(code, (200,), "enable pull requests on %s" % r)
        if pulls_off(tok, [r]):
            sys.exit("READBACK: pull requests still off on %s, stopping before any further repo" % r)


def pr_sync(ex, chg="tsk-2026-12-22-102"):
    repos = [k["repo"] for k in REG["keys"] if k["repo"] != REG["control_repo"] and k.get("status") == "active"]
    uid, tid, team_repos, tok_repos, rules, main_rules = read_sync_state(repos)
    plan = plan_sync(repos, team_repos, rules, uid, tok_repos, main_rules, tid)
    print("registry repos (active, not control):", len(repos))
    print("diff:", fmt_plan(plan))
    for r in plan["skip_main"]:
        print("SKIP no main protection: %s (no exact `main` rule with push whitelist-only that excludes pka-forge-pr; nothing granted)" % r)
    off = pulls_off_sql([r for r in repos if r.lower() not in plan["skip_main"]])
    plan["pulls"] = off
    print("pull requests off (would enable) +%d %s" % (len(off), off))
    if not ex:
        print("dry run: nothing changed")
        return plan
    if plan["malformed"]:
        sys.exit("FAILED: malformed `**` whitelist on %s, nothing written" % plan["malformed"])
    j = Journal(chg)
    j.note("pr-identity-sync-before.txt", fmt_plan(plan))
    touched = sorted(set(plan["team"]) | {r for r, _ in plan["rule"]} | set(plan["token"]))
    rule_ids = dict(plan["rule"])
    with contextlib.ExitStack() as stack:
        tok = stack.enter_context(fat.temp_token(chg + "-sync", "write:admin,write:organization,write:repository", log=print)) if plan["team"] else None
        for r in touched:
            if not main_is_safe(read_main_rules().get(r), uid, tid):
                j.note("journal.log", "ABORT: main protection of %s no longer safe" % r)
                sys.exit("FAILED: main protection of %s changed, stopping before any further mutation" % r)
            if r in plan["team"]:
                j.reversal("rollback-team", tid, r)
                j.note("journal.log", "team add %s" % r)
                code, _ = api(tok, "PUT", "/teams/%s/repos/%s" % (tid, r))
                need(code, (204,), "team repo %s" % r)
            if r in rule_ids:
                j.reversal("rollback-rule", rule_ids[r], uid)
                j.note("journal.log", "rule %s (%s) whitelist add uid" % (rule_ids[r], r))
                old, new = set_rule_wl(rule_ids[r], lambda cur: wl_add(cur, uid))
                j.note("journal.log", "rule %s whitelist %s -> %s" % (rule_ids[r], old, new))
                print("whitelist updated on rule", rule_ids[r])
            if r in plan["token"]:
                j.reversal("rollback-token", r)
                j.note("journal.log", "token restriction add %s" % r)
                o, rp = r.split("/", 1)
                fat.restrict_to_repo(PR_TOKEN, PR_USER, o, rp)
    if off:
        with fat.temp_token(chg + "-pulls", "write:repository", log=print) as wtok:
            enable_pulls_on(wtok, off, j)
    uid, tid, team_repos, tok_repos, rules, main_rules = read_sync_state(repos)
    final_main = read_main_rules()
    regressed = [r for r in touched if not main_is_safe(final_main.get(r), uid, tid)]
    if regressed:
        j.note("journal.log", "FINAL CHECK FAILED: main protection no longer safe on %s" % regressed)
        sys.exit("FAILED: main protection lost on %s after execute; roll back with: %s" % (regressed, j.rb))
    after = plan_sync(repos, team_repos, rules, uid, tok_repos, main_rules, tid)
    j.note("pr-identity-sync-after.txt", "remaining diff: " + fmt_plan(after))
    print("after:", fmt_plan(after))
    if after["team"] or after["rule"] or after["token"] or after["malformed"]:
        sys.exit("READBACK: diff not empty after execute")
    print("evidence:", j.dir)
    return plan


def rollback_team(tid, repo):
    with fat.temp_token("pr-identity-sync-rollback", "write:admin,write:organization,write:repository", log=print) as tok:
        code, _ = api(tok, "DELETE", "/teams/%s/repos/%s" % (int(tid), repo))
        need(code, (204, 404), "remove %s from team %s" % (repo, tid))


def rollback_rule(rid, uid):
    set_rule_wl(rid, lambda cur: wl_remove(cur, uid))
    print("rule %s: uid removed from whitelist" % rid)


def rollback_pulls(repo):
    with fat.temp_token("pr-identity-sync-rollback-pulls", "write:repository", log=print) as tok:
        code, _ = api(tok, "PATCH", "/repos/" + repo, {"has_pull_requests": False})
        need(code, (200, 404), "pull requests off again on %s" % repo)


def rollback_token(repo):
    o, rp = repo.lower().split("/", 1)
    tid = fat.token_id(PR_TOKEN, PR_USER)
    if not tid:
        sys.exit("token %s not found" % PR_TOKEN)
    fat.sql("delete from access_token_resource_repo where token_id=%d and repo_id=(select id from repository where lower(owner_name)=%s and lower_name=%s)"
            % (int(tid), fat.lit(o), fat.lit(rp)), write=True)
    print("token restriction removed for", repo)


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

MERGE_ADMIN_SCOPES = "write:repository"
MERGE_FIELDS = ("enable_merge_whitelist", "merge_whitelist_usernames", "merge_whitelist_teams")


def evidence_root():
    return pathlib.Path(os.environ.get("FORGE_EVIDENCE_DIR") or (pathlib.Path.home() / ".local" / "state" / "pka-forge-evidence"))


def merge_state_strict(rule, what):
    """merge_state, but a rule that lacks a merge field fails closed (no defaulting of a missing value). None lists mean empty."""
    absent = [k for k in MERGE_FIELDS if rule is None or k not in rule]
    if absent:
        sys.exit("FAILED: %s lacks field(s) %s, failing closed" % (what, ",".join(absent)))
    return merge_state(rule)


def merge_state(rule):
    """The three merge-whitelist fields of a branch-protection rule, None lists normalised to []."""
    return {"enable_merge_whitelist": bool(rule.get("enable_merge_whitelist")),
            "merge_whitelist_usernames": list(rule.get("merge_whitelist_usernames") or []),
            "merge_whitelist_teams": list(rule.get("merge_whitelist_teams") or [])}


MERGE_LOCKED = {"enable_merge_whitelist": True, "merge_whitelist_usernames": [], "merge_whitelist_teams": []}


def plan_merge_lock(repo, rule):
    """Pure. rule: the exact `main` rule as the API returns it, or None. Returns (action, why):
    skip (no main rule, or the rule lets pka-forge-pr / team pr-write push main), noop (already locked), lock."""
    if rule is None:
        return "skip", "no main rule (a lock never creates one)"
    absent = [k for k in MERGE_FIELDS if k not in rule]
    if absent:
        return "invalid", "rule has no %s field(s): the pre-state cannot be snapshotted, so no rollback is possible" % ",".join(absent)
    if PR_USER in (rule.get("push_whitelist_usernames") or []) or "pr-write" in (rule.get("push_whitelist_teams") or []):
        return "skip", "main push whitelist contains %s or team pr-write, fix that first" % PR_USER
    if merge_state(rule) == MERGE_LOCKED:
        return "noop", "already locked"
    return "lock", "merge whitelist on and empty (was %s)" % json.dumps(merge_state(rule))


def _ids(raw):
    raw = (raw or "").strip()
    if raw in ("", "null"):
        return []
    try:
        v = json.loads(raw)
    except ValueError:
        sys.exit("FAILED: malformed id list %r in a branch protection row, failing closed" % raw[:40])
    if not isinstance(v, list):
        sys.exit("FAILED: malformed id list in a branch protection row, failing closed")
    return v


def read_main_rules_sql():
    """Exact `main` rules from the database in the API's field names (users and teams as ids, except forge-pr and pr-write by name).
    Dry-run twin of read_main_rule_api: no token."""
    uid = fat.sql("select id from \"user\" where lower_name=%s" % fat.lit(PR_USER))
    tid = fat.sql("select t.id from team t join \"user\" o on o.id=t.org_id where t.lower_name=$$pr-write$$ and o.lower_name=$$vdhict$$")
    if not uid or not tid:
        sys.exit("pr-identity has not run: no user or no team pr-write")
    name = lambda ids, special, label: [label if str(i) == special else "id:%s" % i for i in ids]
    out = {}
    for parts in split_rows(fat.sql("select lower(r.owner_name)||chr(47)||r.lower_name, pb.whitelist_user_i_ds, pb.whitelist_team_i_ds, pb.enable_merge_whitelist, "
                                    "pb.merge_whitelist_user_i_ds, pb.merge_whitelist_team_i_ds from protected_branch pb join repository r on r.id=pb.repo_id "
                                    "where pb.branch_name=$$main$$"), 6, "main rule"):
        out[parts[0]] = {"push_whitelist_usernames": name(_ids(parts[1]), uid, PR_USER), "push_whitelist_teams": name(_ids(parts[2]), tid, "pr-write"),
                         "enable_merge_whitelist": parts[3] == "t",
                         "merge_whitelist_usernames": name(_ids(parts[4]), None, ""), "merge_whitelist_teams": name(_ids(parts[5]), None, "")}
    return out


def read_main_rule_api(tok, repo):
    code, j = api(tok, "GET", "/repos/%s/branch_protections/main" % repo)
    if code == 404:
        return None
    if code != 200 or not isinstance(j, dict):
        sys.exit("FAILED: cannot read main rule of %s (HTTP %s), failing closed" % (repo, code))
    return j


def write_snapshot(d, repo, rule):
    """Pre-snapshot of the whole rule to a mode-600 file BEFORE the mutation (no token in it: rule fields only)."""
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    f = d / ("merge-lock-before-%s.json" % repo.replace("/", "_").lower())
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"repo": repo, "rule": rule, "restore": merge_state(rule)}, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    return f


def merge_lock(ex, repos=None, chg="tsk-2026-12-22-103"):
    """Merge whitelist on and empty on the `main` rule, so pka-forge-pr (and every non-admin) cannot merge through the API.
    forge-land pushes with the deploy key and does not use the merge API. Dry run only reads."""
    repos = repos or [k["repo"] for k in REG["keys"] if k["repo"] != REG["control_repo"] and k.get("status") == "active"]
    d = None
    if not ex:
        # dry run: database reads only, no token minted
        plans = []
        sql_rules = read_main_rules_sql()
        for r in repos:
            action, why = plan_merge_lock(r, sql_rules.get(r.lower()))
            print("%s: %s (%s)" % (r, action.upper(), why))
            plans.append((r, None, action))
        print("merge-lock: %d to lock, %d already locked, %d skipped" % (sum(p[2] == "lock" for p in plans), sum(p[2] == "noop" for p in plans), sum(p[2] == "skip" for p in plans)))
        print("dry run: nothing changed")
        bad = [p[0] for p in plans if p[2] == "invalid"]
        if bad:
            sys.exit("FAILED: rule without merge fields on %s" % bad)
        return plans
    with fat.temp_token(chg + "-merge-lock", MERGE_ADMIN_SCOPES, log=print) as tok:
        plans = []
        for r in repos:
            rule = read_main_rule_api(tok, r)
            action, why = plan_merge_lock(r, rule)
            print("%s: %s (%s)" % (r, action.upper(), why))
            plans.append((r, rule, action))
        bad = [p[0] for p in plans if p[2] == "invalid"]
        if bad:
            sys.exit("FAILED: rule without merge fields on %s, nothing written" % bad)
        todo = [p for p in plans if p[2] == "lock"]
        print("merge-lock: %d to lock, %d already locked, %d skipped" % (len(todo), sum(p[2] == "noop" for p in plans), sum(p[2] == "skip" for p in plans)))
        if not ex:
            print("dry run: nothing changed")
            return plans
        if not todo:
            return plans
        d = evidence_root() / ("%s-merge-lock-%s" % (chg, __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y%m%dT%H%M%SZ")))
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        rb = d / "rollback-merge-lock.sh"
        fd = os.open(rb, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        with os.fdopen(fd, "w") as fh:
            fh.write("#!/bin/sh\n# rollback merge-lock %s: restores each rule's merge whitelist from the mode-600 snapshots (idempotent, run on the Mini)\nset -e\n" % chg)
        for r, rule, _ in todo:
            snap = write_snapshot(d, r, rule)
            with open(rb, "a") as fh:
                fh.write("python3 -I %s rollback-merge-lock %s %s\n" % (shlex.quote(str(HERE / "forge-identities.py")), shlex.quote(r), shlex.quote(str(snap))))
                fh.flush()
                os.fsync(fh.fileno())
            code, _ = api(tok, "PATCH", "/repos/%s/branch_protections/main" % r, dict(MERGE_LOCKED))
            need(code, (200,), "merge lock on %s" % r)
            back = read_main_rule_api(tok, r)
            if back is None or merge_state_strict(back, "readback of main rule of %s" % r) != MERGE_LOCKED:
                sys.exit("READBACK: merge lock not in place on %s; roll back with: %s" % (r, rb))
            for k in ("push_whitelist_usernames", "push_whitelist_teams", "push_whitelist_deploy_keys", "enable_push", "enable_push_whitelist", "required_approvals"):
                if back.get(k) != rule.get(k):
                    sys.exit("READBACK: %s changed on %s by the merge lock; roll back with: %s" % (k, r, rb))
        print("evidence and rollback:", d)
    return plans


def rollback_merge_lock(repo, snapshot):
    snap = json.load(open(snapshot))
    if snap.get("repo") != repo or set(snap.get("restore", {})) != set(MERGE_FIELDS):
        sys.exit("FAILED: snapshot %s does not match %s, nothing written" % (snapshot, repo))
    with fat.temp_token("merge-lock-rollback", MERGE_ADMIN_SCOPES, log=print) as tok:
        code, _ = api(tok, "PATCH", "/repos/%s/branch_protections/main" % repo, snap["restore"])
        need(code, (200,), "restore merge whitelist on %s" % repo)
        back = read_main_rule_api(tok, repo)
        if back is None or merge_state_strict(back, "readback of main rule of %s" % repo) != snap["restore"]:
            sys.exit("READBACK: merge whitelist of %s not restored" % repo)
    print("merge whitelist restored on", repo)


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    ex = "--execute" in sys.argv
    if step == "pr-identity-sync":
        c = [a[6:] for a in sys.argv if a.startswith("--chg=")]
        pr_sync(ex, c[0] if c else "tsk-2026-12-22-102")
        sys.exit(0)
    if step == "merge-lock":
        rp = [a[8:].split(",") for a in sys.argv if a.startswith("--repos=")]
        c = [a[6:] for a in sys.argv if a.startswith("--chg=")]
        merge_lock(ex, rp[0] if rp else None, c[0] if c else "tsk-2026-12-22-103")
        sys.exit(0)
    if step == "rollback-merge-lock":
        rollback_merge_lock(sys.argv[2], sys.argv[3])
        sys.exit(0)
    if step == "rollback-team":
        rollback_team(sys.argv[2], sys.argv[3])
        sys.exit(0)
    if step == "rollback-rule":
        rollback_rule(sys.argv[2], sys.argv[3])
        sys.exit(0)
    if step == "rollback-pulls":
        rollback_pulls(sys.argv[2])
        sys.exit(0)
    if step == "rollback-token":
        rollback_token(sys.argv[2])
        sys.exit(0)
    {"escrow-read": escrow, "pr-identity": pr, "escrow-api-token": escrow_api_token, "enable-pulls": enable_pulls}.get(step, lambda e: sys.exit(__doc__))(ex)
