#!/usr/bin/env python3
"""chg-2026-12-20-058 (Heph, tsk-2026-12-20-802): forge-inventory policy. Deploy keys may push to main only on registry repos
(deploy-keys.json keys + wire_held). Usage: chg-2026-12-20-058-forge-policy.py list | star | revert
  list    print the K1c set (deploy-key main rules on repos outside the registry) and the repos to revert
  star    create the missing '**' rule (shape copied from VDHICT/gezin-dashboard) on registry repos that lack one
  revert  chg-2026-12-20-032 undo on the K1c set (PATCH push_whitelist_deploy_keys=false on the main rule, readback)"""
import importlib.util, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
def load(n, f):
    s = importlib.util.spec_from_file_location(n, os.path.join(HERE, f)); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
c32 = load("c32", "chg-2026-12-20-032-deploykey-main-rule.py")
m = c32.m; sql, lit, log, Api = m.sql, m.lit, m.log, m.Api
reg = json.load(open(os.path.join(HERE, "forge-push", "deploy-keys.json")))
allowed = {k["repo"].lower() for k in reg["keys"]} | {w["repo"].lower() for w in reg.get("wire_held", [])}
def k1c():
    rows = sql("SELECT r.owner_name||'/'||r.name FROM protected_branch pb JOIN repository r ON r.id=pb.repo_id WHERE pb.whitelist_deploy_keys ORDER BY 1")
    return [x for x in rows.splitlines() if x.lower() not in allowed]
def missing_star():
    out = []
    for k in reg["keys"]:
        if k["status"] != "active": continue
        n = sql("SELECT count(*) FROM protected_branch pb JOIN repository r ON r.id=pb.repo_id WHERE lower(r.owner_name||'/'||r.name)=%s AND pb.branch_name='**'" % lit(k["repo"].lower()))
        if n == "0": out.append(k["repo"])
    return out
def main(a):
    if a[0] == "list":
        print("K1c set (%d):" % len(k1c())); [print(" ", x) for x in k1c()]
        print("missing **:", missing_star()); return 0
    if a[0] == "revert":
        return c32.main(["undo"] + k1c())
    if a[0] == "star":
        name, tok = m.mint(); api = Api(tok)
        try:
            code, tmpl = api("GET", "/repos/VDHICT/gezin-dashboard/branch_protections/%2A%2A")
            log("template HTTP %s" % code)
            keep = ("enable_push","enable_push_whitelist","push_whitelist_usernames","push_whitelist_deploy_keys","apply_to_admins",
                    "enable_merge_whitelist","merge_whitelist_usernames","enable_status_check","status_check_contexts","required_approvals",
                    "block_on_rejected_reviews","dismiss_stale_approvals","block_on_outdated_branch","require_signed_commits","protected_file_patterns","unprotected_file_patterns","block_admin_merge_override")
            body = {k: v for k, v in tmpl.items() if k in keep}; body["rule_name"] = "**"
            # the PR identity of chg-035 is not in these repos' team: drop it from the allow-list if present
            body["push_whitelist_usernames"] = [u for u in body.get("push_whitelist_usernames", []) if u != "pka-forge-pr"]
            log("shape: " + json.dumps({k: body[k] for k in ("enable_push","enable_push_whitelist","push_whitelist_usernames","push_whitelist_deploy_keys","apply_to_admins") if k in body}))
            ok = True
            for full in missing_star():
                code, j = api("POST", "/repos/%s/branch_protections" % full, body)
                code2, j2 = api("GET", "/repos/%s/branch_protections/%%2A%%2A" % full)
                good = code in (200, 201) and code2 == 200
                ok = ok and good; log("%-40s POST HTTP %s, readback HTTP %s %s" % (full, code, code2, "OK" if good else "FAIL"))
        finally:
            m.p1.revoke(name, api)
        return 0 if ok else 1
sys.exit(main(sys.argv[1:]))
