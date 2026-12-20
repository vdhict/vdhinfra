#!/usr/bin/env python3
"""chg-2026-12-20-032 (Heph): allow deploy keys on the existing `main` rule of a forge repo, nothing else changed.

Usage: chg-2026-12-20-032-deploykey-main-rule.py apply <owner/repo>...   snapshot the rule, PATCH push_whitelist_deploy_keys=true, read back
       chg-2026-12-20-032-deploykey-main-rule.py undo  <owner/repo>...   PATCH it back to false (snapshot in ops/evidence/chg-2026-12-20-032 is the record)
The rule shape stays as designed (chg-2026-12-20-019); the `**` rule is never touched.
Token: short-lived admforgejo CLI token, deleted by SQL, proven dead (as P1).
"""
import importlib.util, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("p19", os.path.join(HERE, "chg-2026-12-20-019-forge-main-protect.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
p1, log, sql, lit, Api = m.p1, m.log, m.sql, m.lit, m.Api
EVID = os.path.join(HERE, "..", "..", "ops", "evidence", "chg-2026-12-20-032")

def main(argv):
    if len(argv) < 2 or argv[0] not in ("apply", "undo"):
        sys.exit(__doc__)
    mode, repos = argv[0], argv[1:]
    want = "true" if mode == "apply" else "false"
    os.makedirs(EVID, exist_ok=True)
    name, tok = m.mint()
    api = Api(tok)
    ok = True
    try:
        for full in repos:
            code, j = api("GET", "/repos/%s/branch_protections/main" % full)
            if code != 200:
                log("%s: GET rule HTTP %s, skipped" % (full, code)); ok = False; continue
            snap = os.path.join(EVID, full.replace("/", "_") + "-main-rule-before.json")
            if mode == "apply" and not os.path.exists(snap):
                json.dump(j, open(snap, "w"), indent=1)
            body = {"enable_push": j.get("enable_push"), "enable_push_whitelist": j.get("enable_push_whitelist"),
                    "push_whitelist_usernames": j.get("push_whitelist_usernames"), "push_whitelist_deploy_keys": mode == "apply"}
            code, _ = api("PATCH", "/repos/%s/branch_protections/main" % full, body)  # Forgejo applies the deploy-key flag only together with the push fields
            code2, j2 = api("GET", "/repos/%s/branch_protections/main" % full)
            same = all(j2.get(k) == v for k, v in j.items() if k not in ("push_whitelist_deploy_keys", "updated_at"))
            row = sql("SELECT can_push||'/'||enable_whitelist||'/'||whitelist_deploy_keys FROM protected_branch pb JOIN repository r ON r.id=pb.repo_id "
                      "WHERE lower(r.owner_name||'/'||r.name)=%s AND pb.branch_name='main'" % lit(full.lower()))
            good = code == 200 and same and row.endswith("/" + want)
            ok = ok and good
            log("%-40s PATCH HTTP %s, other fields unchanged=%s, readback %s %s" % (full, code, same, row, "OK" if good else "FAIL"))
    finally:
        p1.revoke(name, api)
    log("RESULT %s" % ("OK" if ok else "FAIL"))
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
