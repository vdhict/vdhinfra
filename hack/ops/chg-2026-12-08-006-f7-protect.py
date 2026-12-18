#!/usr/bin/env python3
"""chg-2026-12-08-006 F7 (Argus wq-279, evidence argus-wq279-F7-20261208T064142Z): forge branch/tag protection.

  F7-1 (medium) VDHICT/cluster-wires-exchange: 0 protection rows today. Add
        rule "main": push allowlist = <push-user> + deploy keys, apply_to_admins
        rule "**"  : push allowlist = <push-user>, NO deploy keys, apply_to_admins (no other branch can be created,
                     pushed, force-pushed or deleted by the key, mypka-bot or admforgejo)
        tag  "*"   : allowlist = <push-user>
        Deploy keys only on main: the forge action table (measured 2026-12-18, read-only) shows the exchange-rw key
        (deploy key id 6, logged as VDHICT) has only ever pushed refs/heads/main (699 pushes, last 2026-12-17T06:35Z);
        the repo has one branch (main). The two other keys (ids 7, 17) are read-only.
        Force push and deletion of a protected branch are refused unconditionally by Forgejo 15.0.9
        (routers/private/hook_pre_receive.go), also for admins.
  F7-3 (low) mypka/vault main (rule id 4): PATCH only enable_push_whitelist=true + push_whitelist_usernames=[admforgejo]
        (+ push_whitelist_deploy_keys=false, which it already is). Every other field is left untouched (nil in the PATCH
        = unchanged, routers/api/v1/repo/branch.go EditBranchProtection). This adds no writer: admforgejo is already the
        only identity with write on the register; the allowlist only narrows who may push to main.

Usage: chg-2026-12-08-006-f7-protect.py plan     <scratch-dir> <push-user>   print planned API bodies + SQL; no network
       chg-2026-12-08-006-f7-protect.py test     <scratch-dir> <push-user>   throwaway VDHICT repo, same rules, T1-T12
       chg-2026-12-08-006-f7-protect.py apply    <scratch-dir> <push-user>   pre-state check, F7-1 + F7-3, SQL readback,
                                                                             automatic rollback on mismatch
       chg-2026-12-08-006-f7-protect.py verify   <scratch-dir> <result-json> read-only post-check of the next wire push;
                                                                             rolls back if the forge refused it
       chg-2026-12-08-006-f7-protect.py rollback <scratch-dir> <result-json> SQL restore of the recorded pre-state

Admin token: minted with the Forgejo CLI for admforgejo (site admin), one per run, value held only in this process
(never printed, never written to disk; passed to git through the child environment only). Scopes:
  apply: write:repository only (branch_protections / tag_protections live under /repos/{owner}/{repo}, which
         Forgejo 15.0.9 api.go guards with AccessTokenScopeCategoryRepository).
  test : write:repository,write:organization (POST /orgs/VDHICT/repos to create the throwaway is under the /orgs/{org}
         group, AccessTokenScopeCategoryOrganization).
The token is deleted by SQL in a finally block and proven dead (row count 0 and GET /user -> 401). If it survives
the script stops with exit 3 (STOP rule).

Stop rules (apply): refuse unless the live pre-state equals the recorded one exactly: exchange repo id 21 with 0
protected_branch + 0 protected_tag rows and deploy keys {6 exchange-rw rw, 7 ro, 17 ro}; vault repo id 22 with exactly
one rule (id 4, full row below) and 0 tag rules; admforgejo = id 1 site admin; <push-user> = sheijden id 10.
Any API error or readback mismatch -> automatic rollback (below) -> exit 1. Token survives -> exit 3.

Rollback (SQL on the CNPG primary, ids from the result json written by apply; pre-state ids: exchange had none,
vault rule id 4):
  DELETE FROM protected_branch WHERE repo_id=21 AND id IN (<new main id>, <new ** id>);
  DELETE FROM protected_tag    WHERE repo_id=21 AND id IN (<new * id>);
  UPDATE protected_branch SET enable_whitelist=false, whitelist_user_i_ds='null', whitelist_deploy_keys=false,
         updated_unix=1791728597 WHERE id=4 AND repo_id=22;
followed by a readback that must equal the recorded pre-state.
"""
import datetime
import json
import os
import subprocess
import sys
import time

FORGE = "https://forge.bluejungle.net"
SSH_HOST = "forge-ssh.bluejungle.net"
NS = "devtools"
PG_CLUSTER = "forge-pg"
ORG = "VDHICT"
ADMIN = "admforgejo"
ADMIN_ID = "1"
PUSH_USER_ID = "10"          # sheijden, the team's MacBook push identity (apply refuses any other)
EXCHANGE, EXCHANGE_ID = "VDHICT/cluster-wires-exchange", "21"
VAULT, VAULT_ID, VAULT_RULE_ID = "mypka/vault", "22", "4"
EXCHANGE_KEYS_PRE = "6|exchange-rw|2\n7|macbook-vault-hook|1\n17|atlas-i9-c2-to-atlas-ro|1"

# protected_branch columns as measured on Forgejo 15.0.9 (2026-12-18); queried by name so order is fixed here
PB_COLS = ["id", "repo_id", "branch_name", "can_push", "enable_whitelist", "whitelist_user_i_ds", "whitelist_team_i_ds",
           "enable_merge_whitelist", "whitelist_deploy_keys", "merge_whitelist_user_i_ds", "merge_whitelist_team_i_ds",
           "enable_status_check", "status_check_contexts", "enable_approvals_whitelist", "approvals_whitelist_user_i_ds",
           "approvals_whitelist_team_i_ds", "required_approvals", "block_on_rejected_reviews",
           "block_on_official_review_requests", "block_on_outdated_branch", "dismiss_stale_approvals",
           "ignore_stale_approvals", "require_signed_commits", "protected_file_patterns", "unprotected_file_patterns",
           "apply_to_admins", "created_unix", "updated_unix"]
VAULT_RULE_PRE = "4|22|main|t|f|null|null|f|f|null|null|f|null|f|null|null|0|f|f|f|f|f|f|||t|1791728597|1791728597"
VAULT_CHANGED = {"enable_whitelist": "t", "whitelist_user_i_ds": "[%s]" % ADMIN_ID, "whitelist_deploy_keys": "f"}
LIST_COLS = {c for c in PB_COLS if c.endswith("_i_ds") or c == "status_check_contexts"}


def body_rule(name, push_user, deploy_keys):
    return {"rule_name": name, "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [push_user],
            "push_whitelist_deploy_keys": deploy_keys, "apply_to_admins": True}


def body_tag(push_user):
    return {"name_pattern": "*", "whitelist_usernames": [push_user]}


# enable_push must be sent: EditBranchProtection only reads enable_push_whitelist inside the enable_push branch.
BODY_VAULT = {"enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": [ADMIN],
              "push_whitelist_deploy_keys": False}


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def log(*a):
    print(now(), *a, flush=True)


def kc(*args):
    return subprocess.run(["kubectl", "-n", NS, *args], capture_output=True, check=True).stdout.decode()


_PRIMARY = []


def primary():
    if not _PRIMARY:
        p = kc("get", "clusters.postgresql.cnpg.io", PG_CLUSTER, "-o", "jsonpath={.status.currentPrimary}").strip()
        if not p.startswith(PG_CLUSTER + "-"):
            raise SystemExit("STOP: cannot resolve the CNPG primary of %s" % PG_CLUSTER)
        _PRIMARY.append(p)
        log("forge DB primary: %s" % p)
    return _PRIMARY[0]


def sql(statement, write=False):
    pre = "" if write else "SET default_transaction_read_only=on; "
    return kc("exec", primary(), "-c", "postgres", "--", "psql", "-U", "postgres", "-d", "forgejo", "-At", "-q",
              "-v", "ON_ERROR_STOP=1", "-c", pre + statement).strip()


def lit(s):
    return "'" + s.replace("'", "''") + "'"


def norm(col, v):
    return "null" if col in LIST_COLS and v in ("", "null", "[]") else v


def pb_rows(where):
    out = sql("SELECT %s FROM protected_branch WHERE %s ORDER BY id" % (", ".join(PB_COLS), where))
    return [dict(zip(PB_COLS, l.split("|"))) for l in out.splitlines() if l]


def pt_rows(where):
    out = sql("SELECT id, repo_id, name_pattern, allowlist_user_i_ds, allowlist_team_i_ds FROM protected_tag WHERE %s ORDER BY id" % where)
    return [dict(zip(["id", "repo_id", "name_pattern", "allowlist_user_i_ds", "allowlist_team_i_ds"], l.split("|"))) for l in out.splitlines() if l]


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


def mint(name, scopes):
    tok = kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", ADMIN, "--token-name", name, "--scopes", scopes, "--raw").strip()
    if not tok or "\n" in tok:
        raise SystemExit("STOP: unexpected CLI output while minting (not shown)")
    log("minted %s token %s (%s), value not shown" % (ADMIN, name, scopes))
    return tok


def revoke(name, tok):
    """Delete the token by SQL and prove it dead. Exit 3 (STOP) if it survives."""
    sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % lit(name), write=True)
    sql("DELETE FROM access_token WHERE name=%s" % lit(name), write=True)
    left = sql("SELECT count(*) FROM access_token WHERE name=%s" % lit(name))
    code = Api(tok)("GET", "/user")[0] if tok else 401
    log("token %s rows left: %s; GET /user with the deleted token -> HTTP %s" % (name, left, code))
    if left != "0" or code != 401:
        log("STOP: TOKEN SURVIVED (%s rows, HTTP %s). Delete it by name in the forge DB and re-check before anything else." % (left, code))
        sys.exit(3)


def with_token(scopes, fn):
    name = "chg-2026-12-08-006-f7-%s" % stamp()
    tok = None
    try:
        tok = mint(name, scopes)
        return fn(Api(tok), tok)
    finally:
        revoke(name, tok)


def admin_git_env(tok):
    # the token only reaches git through this child environment; the inline helper reads it from there
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", F7_TOKEN=tok)


ADMIN_HELPER = ["-c", "credential.helper=", "-c",
                "credential.helper=!f() { echo username=%s; echo \"password=$F7_TOKEN\"; }; f" % ADMIN]


def f7_1_rules(api, full, push_user):
    res = []
    res.append(("main",) + api("POST", "/repos/%s/branch_protections" % full, body_rule("main", push_user, True)))
    res.append(("**",) + api("POST", "/repos/%s/branch_protections" % full, body_rule("**", push_user, False)))
    res.append(("tag *",) + api("POST", "/repos/%s/tag_protections" % full, body_tag(push_user)))
    for n, code, j in res:
        log("F7-1 %s rule %-6s -> HTTP %s %s" % (full, n, code, (j or {}).get("message", "") if code >= 300 else ""))
    return all(code in (200, 201) for _, code, _ in res)


def f7_3_patch(api, full, rule):
    code, j = api("PATCH", "/repos/%s/branch_protections/%s" % (full, rule), BODY_VAULT)
    log("F7-3 %s rule %s PATCH -> HTTP %s %s" % (full, rule, code, (j or {}).get("message", "") if code >= 300 else ""))
    return code == 200


def check_f7_1(repo_id, push_uid):
    ok = True
    want = {"main": "t", "**": "f"}
    rows = pb_rows("repo_id=%s" % repo_id)
    tags = pt_rows("repo_id=%s" % repo_id)
    for r in rows:
        log("  readback protected_branch %s" % "|".join(r[c] for c in PB_COLS))
    for t in tags:
        log("  readback protected_tag %s" % "|".join(t.values()))
    got = {r["branch_name"]: r for r in rows if r["branch_name"] in want}
    for name, dk in want.items():
        r = got.get(name)
        good = bool(r) and (r["can_push"], r["enable_whitelist"], r["whitelist_user_i_ds"], norm("whitelist_team_i_ds", r["whitelist_team_i_ds"]),
                            r["whitelist_deploy_keys"], r["apply_to_admins"]) == ("t", "t", "[%s]" % push_uid, "null", dk, "t")
        log("  check rule %-4s %s" % (name, "OK" if good else "MISMATCH"))
        ok = ok and good
    tg = [t for t in tags if t["name_pattern"] == "*"]
    good = len(tg) == 1 and tg[0]["allowlist_user_i_ds"] == "[%s]" % push_uid and norm("whitelist_team_i_ds", tg[0]["allowlist_team_i_ds"]) == "null"
    log("  check tag  *    %s" % ("OK" if good else "MISMATCH"))
    return ok and good, [r["id"] for r in rows if r["branch_name"] in want], [t["id"] for t in tg]


def check_f7_3(pre_row, post_row):
    """Only the intended columns may differ (updated_unix aside); JSON list columns compare null == [] == empty."""
    bad = []
    for c in PB_COLS:
        if c == "updated_unix":
            continue
        exp = VAULT_CHANGED.get(c, pre_row[c])
        if norm(c, post_row.get(c, "?")) != norm(c, exp):
            bad.append("%s: want %s got %s" % (c, exp, post_row.get(c)))
    log("  check F7-3 field diff: %s" % ("OK (only enable_whitelist, whitelist_user_i_ds changed)" if not bad else "MISMATCH " + "; ".join(bad)))
    return not bad


def write_once(path, obj):
    with open(path, "x") as f:
        json.dump(obj, f, indent=1)
    log("wrote %s" % path)


# ---------------------------------------------------------------- plan (no network, no kubectl, no token)
def plan(scratch, push_user):
    print("PLAN chg-2026-12-08-006 F7 (dry run: nothing is contacted, no token is minted)")
    print("token: forgejo admin user generate-access-token --username %s --scopes write:repository (apply) | "
          "write:repository,write:organization (test, throwaway repo in org %s); SQL delete in finally; GET /user must be 401" % (ADMIN, ORG))
    print("pre-state required: exchange id %s 0 branch / 0 tag rules, keys %s; vault rule %s" % (EXCHANGE_ID, EXCHANGE_KEYS_PRE.replace("\n", ", "), VAULT_RULE_PRE))
    for name, dk in (("main", True), ("**", False)):
        print("POST %s/api/v1/repos/%s/branch_protections %s" % (FORGE, EXCHANGE, json.dumps(body_rule(name, push_user, dk))))
    print("POST %s/api/v1/repos/%s/tag_protections %s" % (FORGE, EXCHANGE, json.dumps(body_tag(push_user))))
    print("PATCH %s/api/v1/repos/%s/branch_protections/main %s" % (FORGE, VAULT, json.dumps(BODY_VAULT)))
    print("expected vault rule after: %s with %s (updated_unix new)" % (VAULT_RULE_PRE, VAULT_CHANGED))
    print("rollback SQL: DELETE FROM protected_branch WHERE repo_id=%s AND id IN (<new>); DELETE FROM protected_tag WHERE repo_id=%s AND id IN (<new>); "
          "UPDATE protected_branch SET enable_whitelist=false, whitelist_user_i_ds='null', whitelist_deploy_keys=false, updated_unix=1791728597 "
          "WHERE id=%s AND repo_id=%s" % (EXCHANGE_ID, EXCHANGE_ID, VAULT_RULE_ID, VAULT_ID))
    return 0


# ---------------------------------------------------------------- test (throwaway repo)
def test(scratch, push_user):
    ts = stamp()
    repo = "atlas-f7-throwaway-%s" % ts.lower()
    full = "%s/%s" % (ORG, repo)
    keyf = os.path.join(scratch, "f7-throwaway-%s_ed25519" % ts)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "f7-throwaway", "-f", keyf], check=True)
    os.chmod(keyf, 0o600)
    push_uid = sql("SELECT id FROM \"user\" WHERE lower_name=%s" % lit(push_user.lower()))
    if not push_uid:
        raise SystemExit("push user %s not found" % push_user)
    results = {}
    state = {"allpass": False}

    def run(api, tok):
        env_admin = admin_git_env(tok)
        env_key = dict(os.environ, GIT_SSH_COMMAND="ssh -i %s -o IdentitiesOnly=yes -o IdentityAgent=none -o HostKeyAlias=%s "
                       "-o StrictHostKeyChecking=yes" % (keyf, SSH_HOST), GIT_TERMINAL_PROMPT="0")
        try:
            code, _ = api("POST", "/orgs/%s/repos" % ORG, {"name": repo, "private": True, "auto_init": True, "default_branch": "main",
                                                           "description": "chg-2026-12-08-006 F7 throwaway; deleted after the tests"})
            log("create %s -> HTTP %s" % (full, code))
            if code != 201:
                raise SystemExit("throwaway repo not created")
            code, j = api("POST", "/repos/%s/keys" % full, {"title": "f7-throwaway-write", "key": open(keyf + ".pub").read().strip(), "read_only": False})
            log("deploy key (write) on throwaway -> HTTP %s id=%s" % (code, (j or {}).get("id")))
            for b in ("probe/nonff", "vaultshape"):
                log("branch %s -> HTTP %s" % (b, api("POST", "/repos/%s/branches" % full, {"new_branch_name": b, "old_ref_name": "main"})[0]))
            log("tag v0 -> HTTP %s" % api("POST", "/repos/%s/tags" % full, {"tag_name": "v0", "target": "main"})[0])
            # vault shape = the live vault rule's pre-state (can_push, no allowlist, no deploy keys, apply_to_admins)
            code, _ = api("POST", "/repos/%s/branch_protections" % full, {"rule_name": "vaultshape", "enable_push": True,
                                                                          "enable_push_whitelist": False, "apply_to_admins": True})
            log("vault-shape rule -> HTTP %s" % code)
            if not f7_1_rules(api, full, push_user):
                raise SystemExit("F7-1 rules not applied on the throwaway")
            o, r = full.lower().split("/")
            rid = sql("SELECT id FROM repository WHERE lower(owner_name)=%s AND lower_name=%s" % (lit(o), lit(r)))
            vs_pre = pb_rows("repo_id=%s AND branch_name='vaultshape'" % rid)[0]
            if not f7_3_patch(api, full, "vaultshape"):
                raise SystemExit("F7-3 patch failed on the throwaway")
            vs_post = pb_rows("repo_id=%s AND branch_name='vaultshape'" % rid)[0]
            ok1, _, _ = check_f7_1(rid, push_uid)
            results["T11 F7-1 rule readback (expect OK)"] = (0 if ok1 else 1, "rules main, **, tag *")
            results["T12 F7-3 only allowlist fields changed (expect OK)"] = (0 if check_f7_3(vs_pre, vs_post) else 1, "vaultshape row diff")
            time.sleep(3)

            wd = os.path.join(scratch, "f7-wd-%s" % ts)
            url_ssh = "git@%s:%s.git" % (SSH_HOST, full)
            url_https = "%s/%s.git" % (FORGE, full)
            subprocess.run(["git", "clone", "-q", url_ssh, wd], env=env_key, check=True, capture_output=True)

            def sh(*a):
                return subprocess.run(["git", "-C", wd, *a], capture_output=True, text=True, check=True, env=env_key).stdout.strip()

            def commit(msg):
                sh("-c", "user.name=atlas-f7", "-c", "user.email=atlas-f7@invalid", "commit", "-q", "--allow-empty", "-m", msg)
                return sh("rev-parse", "HEAD")

            def at(ref):
                sh("fetch", "-q", url_ssh, ref)
                sh("reset", "-q", "--hard", "FETCH_HEAD")
                return sh("rev-parse", "HEAD")

            def orphan(msg):
                return sh("-c", "user.name=atlas-f7", "-c", "user.email=atlas-f7@invalid", "commit-tree", sh("rev-parse", "HEAD^{tree}"), "-m", msg)

            kpush = lambda *a: git(["-C", wd, "push", *a], env_key)
            apush = lambda *a: git(["-C", wd, *ADMIN_HELPER, "push", *a], env_admin)

            head0 = at("refs/heads/main")
            c1 = commit("T1 ff")
            results["T1 key ff push main (expect accepted: the wire's job)"] = kpush(url_ssh, "HEAD:refs/heads/main")
            results["T2 key force push main (expect refused)"] = kpush("--force", url_ssh, "%s:refs/heads/main" % orphan("T2 force"))
            results["T3 key delete main (expect refused)"] = kpush(url_ssh, ":refs/heads/main")
            p0 = at("refs/heads/probe/nonff")
            commit("T4 ff probe")
            results["T4 key ff push probe/nonff (expect refused: ** has no deploy keys)"] = kpush(url_ssh, "HEAD:refs/heads/probe/nonff")
            results["T5a NON-FF probe: key force push probe/nonff (expect refused)"] = kpush("--force", url_ssh, "%s:refs/heads/probe/nonff" % orphan("T5a"))
            results["T5b NON-FF probe: admin token force push probe/nonff (expect refused)"] = apush("--force", url_https, "%s:refs/heads/probe/nonff" % orphan("T5b"))
            results["T6 key create branch probe/new (expect refused)"] = kpush(url_ssh, "HEAD:refs/heads/probe/new")
            results["T7 key delete probe/nonff (expect refused)"] = kpush(url_ssh, ":refs/heads/probe/nonff")
            results["T8a key create tag t1 (expect refused)"] = kpush(url_ssh, "HEAD:refs/tags/t1")
            results["T8b key delete tag v0 (expect refused)"] = kpush(url_ssh, ":refs/tags/v0")
            at("refs/heads/main")
            commit("T9 admin ff")
            results["T9 admin token ff push main (expect refused: not on allowlist, apply_to_admins)"] = apush(url_https, "HEAD:refs/heads/main")
            at("refs/heads/vaultshape")
            v1 = commit("T10a admin ff vaultshape")
            results["T10a admin token ff push vaultshape (expect accepted: register writer kept)"] = apush(url_https, "HEAD:refs/heads/vaultshape")
            commit("T10b key ff vaultshape")
            results["T10b key ff push vaultshape (expect refused)"] = kpush(url_ssh, "HEAD:refs/heads/vaultshape")
            results["T10c admin token force push vaultshape (expect refused)"] = apush("--force", url_https, "%s:refs/heads/vaultshape" % orphan("T10c"))

            def tip(b):
                return sql("SELECT left(commit_id,10) FROM branch WHERE repo_id=%s AND name=%s AND NOT is_deleted" % (rid, lit(b)))
            tips = {"main": (tip("main"), c1[:10]), "probe/nonff": (tip("probe/nonff"), p0[:10]), "vaultshape": (tip("vaultshape"), v1[:10]),
                    "probe/new": (tip("probe/new"), "")}
            log("tips after tests (got, want): %s" % tips)
            log("RESULTS")
            expect_ok = {k for k in results if "expect accepted" in k or "expect OK" in k}
            allpass = True
            for k, (rc, line) in results.items():
                passed = (rc == 0) if k in expect_ok else (rc != 0)
                allpass = allpass and passed
                log("  %s %-86s exit=%s | %s" % ("PASS" if passed else "FAIL", k, rc, line[:200]))
            tips_ok = all(g == w for g, w in tips.values())
            log("  %s branch tips unchanged except the accepted pushes" % ("PASS" if tips_ok else "FAIL"))
            state["allpass"] = allpass and tips_ok and bool(head0)
            log("ALL T1-T12 %s" % ("PASS" if state["allpass"] else "FAIL"))
        finally:
            log("delete throwaway %s -> HTTP %s" % (full, api("DELETE", "/repos/%s" % full)[0]))

    with_token("write:repository,write:organization", run)
    print("KEYFILE %s (throwaway key; move aside, do not reuse)" % keyf)
    return 0 if state["allpass"] else 1


# ---------------------------------------------------------------- apply
def precheck(push_user):
    errs = []
    if sql("SELECT id||'|'||is_admin FROM \"user\" WHERE lower_name=%s" % lit(ADMIN)) != ADMIN_ID + "|t":
        errs.append("admforgejo is not id 1 site admin")
    if sql("SELECT id FROM \"user\" WHERE lower_name=%s" % lit(push_user.lower())) != PUSH_USER_ID:
        errs.append("push user %s is not id %s (recorded: sheijden)" % (push_user, PUSH_USER_ID))
    if sql("SELECT lower(owner_name)||'/'||lower_name FROM repository WHERE id=%s" % EXCHANGE_ID) != EXCHANGE.lower():
        errs.append("repo id %s is not %s" % (EXCHANGE_ID, EXCHANGE))
    if sql("SELECT lower(owner_name)||'/'||lower_name FROM repository WHERE id=%s" % VAULT_ID) != VAULT.lower():
        errs.append("repo id %s is not %s" % (VAULT_ID, VAULT))
    n = (sql("SELECT count(*) FROM protected_branch WHERE repo_id=%s" % EXCHANGE_ID), sql("SELECT count(*) FROM protected_tag WHERE repo_id=%s" % EXCHANGE_ID))
    if n != ("0", "0"):
        errs.append("exchange protected_branch/tag rows %s, recorded 0/0" % (n,))
    keys = sql("SELECT id||'|'||name||'|'||mode FROM deploy_key WHERE repo_id=%s ORDER BY id" % EXCHANGE_ID)
    if keys != EXCHANGE_KEYS_PRE:
        errs.append("exchange deploy keys differ from the recorded set")
    vrows = pb_rows("repo_id=%s" % VAULT_ID)
    if len(vrows) != 1 or "|".join(vrows[0][c] for c in PB_COLS) != VAULT_RULE_PRE:
        errs.append("vault rules differ from the recorded row (%d rows)" % len(vrows))
    if sql("SELECT count(*) FROM protected_tag WHERE repo_id=%s" % VAULT_ID) != "0":
        errs.append("vault has tag rules, recorded 0")
    for e in errs:
        log("PRE-STATE MISMATCH: %s" % e)
    return not errs, (vrows[0] if vrows else None)


def apply(scratch, push_user):
    ok, vault_pre = precheck(push_user)
    if not ok:
        raise SystemExit("STOP: pre-state differs from the recorded one; nothing written")
    log("pre-state matches the record (exchange 0/0 rules, keys 6/7/17, vault rule 4 unchanged since 2026-10-11)")
    pre_max = sql("SELECT coalesce(max(id),0) FROM protected_branch"), sql("SELECT coalesce(max(id),0) FROM protected_tag")
    ts = stamp()
    write_once(os.path.join(scratch, "f7-apply-pre-%s.json" % ts), {"chg": "chg-2026-12-08-006", "ts": now(), "vault_rule_pre": VAULT_RULE_PRE,
                                                                    "exchange_rules_pre": 0, "max_ids_pre": pre_max})
    t0 = int(time.time())
    def writes(api, tok):
        try:
            return f7_1_rules(api, EXCHANGE, push_user) and f7_3_patch(api, VAULT, "main")
        except Exception as e:   # any failure falls through to readback + automatic rollback
            log("API step raised %s" % type(e).__name__)
            return False
    api_ok = with_token("write:repository", writes)
    log("readback")
    ok1, bids, tids = check_f7_1(EXCHANGE_ID, PUSH_USER_ID)
    vpost = pb_rows("id=%s" % VAULT_RULE_ID)
    log("  readback vault %s" % ("|".join(vpost[0][c] for c in PB_COLS) if vpost else "MISSING"))
    ok3 = bool(vpost) and check_f7_3(vault_pre, vpost[0])
    # every row on the exchange is new (pre-state 0); record them all so a partial apply is rolled back too
    result = {"chg": "chg-2026-12-08-006", "ts": now(), "applied_unix": t0,
              "exchange_branch_ids": [r["id"] for r in pb_rows("repo_id=%s" % EXCHANGE_ID)],
              "exchange_tag_ids": [t["id"] for t in pt_rows("repo_id=%s" % EXCHANGE_ID)], "vault_rule_id": VAULT_RULE_ID}
    rpath = os.path.join(scratch, "f7-apply-result-%s.json" % ts)
    write_once(rpath, result)
    if api_ok and ok1 and ok3:
        log("APPLY PASS. Post-check of the live wire: run 'verify %s %s' after the next exchange-rw push "
            "(a fast-forward to main must land; rollback is automatic if the forge refused it)." % (scratch, rpath))
        return 0
    log("APPLY FAIL (api=%s F7-1=%s F7-3=%s): automatic rollback" % (api_ok, ok1, ok3))
    rollback(scratch, rpath)
    return 1


# ---------------------------------------------------------------- verify (read-only unless the forge refused the wire)
def verify(scratch, rpath):
    res = json.load(open(rpath))
    t0 = res["applied_unix"]
    pushes = sql("SELECT count(*) FROM action WHERE repo_id=%s AND op_type=5 AND ref_name='refs/heads/main' AND created_unix>%d" % (EXCHANGE_ID, t0))
    keyused = sql("SELECT to_timestamp(p.updated_unix) FROM deploy_key d JOIN public_key p ON p.id=d.key_id WHERE d.id=6 AND p.updated_unix>%d" % t0)
    since = datetime.datetime.fromtimestamp(t0, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    logs = subprocess.run(["kubectl", "-n", NS, "logs", "deploy/forgejo", "-c", "forgejo", "--since-time", since],
                          capture_output=True, text=True).stdout.splitlines()
    refused = [l for l in logs if "cluster-wires-exchange" in l.lower() and any(w in l.lower() for w in ("protected", "not allowed", "forbidden"))]
    log("since %s: main pushes %s, exchange-rw key last used %s, forge refusals on the exchange %d%s" % (
        since, pushes, keyused or "not since apply", len(refused), (" | " + refused[0][:200]) if refused else ""))
    if refused:
        log("VERIFY FAIL: the forge refused a push on the exchange; automatic rollback")
        rollback(scratch, rpath)
        return 1
    if pushes != "0":
        log("VERIFY PASS: the wire fast-forwarded main under the new rules")
        return 0
    log("VERIFY PENDING: no exchange push since apply yet; run again after the next wire run")
    return 2


# ---------------------------------------------------------------- rollback (SQL, no token)
def rollback(scratch, rpath):
    res = json.load(open(rpath))
    ids = lambda xs: ",".join(str(int(x)) for x in xs)
    if res["exchange_branch_ids"]:
        sql("DELETE FROM protected_branch WHERE repo_id=%s AND id IN (%s)" % (EXCHANGE_ID, ids(res["exchange_branch_ids"])), write=True)
    if res["exchange_tag_ids"]:
        sql("DELETE FROM protected_tag WHERE repo_id=%s AND id IN (%s)" % (EXCHANGE_ID, ids(res["exchange_tag_ids"])), write=True)
    sql("UPDATE protected_branch SET enable_whitelist=false, whitelist_user_i_ds='null', whitelist_deploy_keys=false, "
        "updated_unix=1791728597 WHERE id=%s AND repo_id=%s" % (VAULT_RULE_ID, VAULT_ID), write=True)
    n = (sql("SELECT count(*) FROM protected_branch WHERE repo_id=%s" % EXCHANGE_ID), sql("SELECT count(*) FROM protected_tag WHERE repo_id=%s" % EXCHANGE_ID))
    v = pb_rows("id=%s" % VAULT_RULE_ID)
    vrow = "|".join(v[0][c] for c in PB_COLS) if v else "MISSING"
    good = n == ("0", "0") and bool(v) and all(norm(c, v[0][c]) == norm(c, p) for c, p in zip(PB_COLS, VAULT_RULE_PRE.split("|")))
    log("rollback readback: exchange rules %s, vault rule %s -> %s" % (n, vrow, "PRE-STATE RESTORED" if good else "NOT RESTORED"))
    return 0 if good else 4


if __name__ == "__main__":
    modes = {"plan": plan, "test": test, "apply": apply, "verify": verify, "rollback": rollback}
    if len(sys.argv) != 4 or sys.argv[1] not in modes:
        sys.exit(__doc__)
    if not os.path.isdir(sys.argv[2]):
        sys.exit("scratch dir %s does not exist" % sys.argv[2])
    sys.exit(modes[sys.argv[1]](sys.argv[2], sys.argv[3]))
