#!/usr/bin/env python3
"""chg-2026-10-05-031 wq-166 T1 part B: push-allowlist rules on the repos that keep the Actions unit on.
Argus argus-t1-rules-20261127T090325Z.txt G1 (fresh snapshot, write-once), G2 (one short-lived admforgejo token,
write:repository, deleted + 401 readback), G3 (plain main rule before "**", admforgejo only on "**"), G7 (GET readback diff
+ non-allowlisted push probe), G8 (automatic per-repo rollback when the readback diff is not empty).
Team decision Larry 123316 point 3 = (a) strict: tag rule "*" = sheijden only.
Usage: script.py <evidence-dir> <UTCSTAMP> <scratch-dir> [--apply]       Nothing secret is printed.
Applies ONLY to APPLY (G4-clean repos); SNAP covers all 9 in scope.
"""
import json, os, subprocess, sys, datetime, importlib.util
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpc", os.path.join(HERE, "forge-push-cli-token.py"))
fpc = importlib.util.module_from_spec(spec); spec.loader.exec_module(fpc)
fpst = fpc.fpst
ev, stamp, scratch = sys.argv[1], sys.argv[2], sys.argv[3]
apply_ = "--apply" in sys.argv
SNAP = ["VDHICT/passkey-point", "VDHICT/passkey-point-docs", "VDHICT/gezin-dashboard", "VDHICT/print3d",
        "VDHICT/print3d-mini", "VDHICT/doc-extract-local", "mypka-bot/passkey-point-dotnet", "VDHICT/cluster-wires",
        "VDHICT/secure-access-mobile-app"]
# G4 (20261127T1133Z): admforgejo pushed to main in 30d on passkey-point, gezin-dashboard, print3d, print3d-mini,
# doc-extract-local, secure-access-mobile-app -> held, reported before apply. Clean: the three below.
S, SA = ["sheijden"], ["sheijden", "admforgejo"]
PLAN1 = {  # repo: (main users or None = keep existing default-branch rule, "**" users, tag "*" users or None = keep existing)
    "VDHICT/passkey-point-docs": (None, SA, S),
    "mypka-bot/passkey-point-dotnet": (["sheijden", "mypka-bot"], ["sheijden", "mypka-bot", "admforgejo"], S),
    "VDHICT/cluster-wires": (None, SA, None),  # main row 13 + tag row 2 stay as is
}
# Phase 2 (Atlas decision 20261127, G4 GO): main WITHOUT admforgejo; admforgejo only on "**"; tag "*" sheijden only.
# gezin-dashboard: mypka-bot has READ access only (access mode 1, measured 20261127T1140Z), the forge drops it from any
# allowlist (silent) -> left off; it cannot push there today either. passkey-point-dotnet: sheijden + admforgejo have no
# write access -> mypka-bot-only rules (Atlas decision); this ENDS the interim admforgejo route on that repo.
PLAN2 = {r: (S, SA, S) for r in ["VDHICT/passkey-point", "VDHICT/gezin-dashboard", "VDHICT/print3d", "VDHICT/print3d-mini",
                                  "VDHICT/doc-extract-local", "VDHICT/secure-access-mobile-app"]}
PLAN2["mypka-bot/passkey-point-dotnet"] = (["mypka-bot"], ["mypka-bot"], ["mypka-bot"])
DONE2 = {  # applied in run 20261127T113621Z; phase 2 re-reads them (no writes) so all 9 readbacks are in one file
    "VDHICT/passkey-point-docs": ([("main", ["docs-bot", "admforgejo"]), ("**", SA)], [("*", S)]),
    "VDHICT/cluster-wires": ([("main", S), ("runner/**", S), ("teamregie/**", S), ("cutover/**", S), ("main-pre-*", S), ("**", SA)], [("*", S)]),
}
PHASE2 = "--phase2" in sys.argv
PLAN = PLAN2 if PHASE2 else PLAN1
OUT = open(os.path.join(ev, "t1-rules%s-%s-%s.txt" % ("-p2" if PHASE2 else "", "run" if apply_ else "dry", stamp)), "x")
def log(s): print(s); OUT.write(s + "\n"); OUT.flush()

def api(tok, method, path, body=None):
    cfg = "url = \"%s/api/v1%s\"\nrequest = \"%s\"\nheader = \"Authorization: token %s\"\nheader = \"Content-Type: application/json\"\n" % (fpst.FORGE, path, method, tok)
    if body is not None: cfg += "data = \"%s\"\n" % json.dumps(body).replace('"', '\\"')
    r = subprocess.run(["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-K", "-"], input=cfg.encode(), capture_output=True).stdout.decode()
    t, _, c = r.rpartition("\n"); return int(c), t

def branch_body(name, users):
    return {"rule_name": name, "enable_push": True, "enable_push_whitelist": True, "push_whitelist_usernames": users,
            "push_whitelist_teams": [], "push_whitelist_deploy_keys": False, "apply_to_admins": True}

def strip(rules):  # timestamps change on nothing we do; compare the rest
    return sorted([{k: v for k, v in r.items() if k not in ("created_at", "updated_at")} for r in rules],
                  key=lambda r: r.get("rule_name") or r.get("name_pattern") or "")

def check_new(r, want):  # G7 field diff for a rule we added
    d = []
    for k in ("enable_push", "enable_push_whitelist", "apply_to_admins"):
        if r.get(k) is not True: d.append("%s=%s" % (k, r.get(k)))
    if sorted(r.get("push_whitelist_usernames") or []) != sorted(want): d.append("users=%s" % r.get("push_whitelist_usernames"))
    if r.get("push_whitelist_deploy_keys"): d.append("deploy_keys=true")
    if r.get("push_whitelist_teams"): d.append("teams=%s" % r.get("push_whitelist_teams"))
    return d

log("T1 rules %s, stamp %s, apply=%s. Heph." % ("chg-2026-10-05-031", stamp, apply_))
for full, (m, s, t) in PLAN.items():
    log("plan %s: main=%s  **=%s  tag*=%s" % (full, m or "keep existing", s, t or "keep existing"))
if not apply_: sys.exit(0)

name = "chg-2026-10-05-031-t1r-%s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
tok = fpc.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", fpc.USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
log("G2 minted token %s (admforgejo, write:repository), value not shown" % name)
snap, added, results, bad_any = {}, {}, {}, False
try:
    for full in SNAP:  # G1
        c2, t2 = api(tok, "GET", "/repos/%s/branch_protections" % full); c3, t3 = api(tok, "GET", "/repos/%s/tag_protections" % full)
        c1, t1 = api(tok, "GET", "/repos/" + full)
        if (c1, c2, c3) != (200, 200, 200): raise SystemExit("G1 snapshot failed %s %s" % (full, (c1, c2, c3)))
        snap[full] = {"has_actions": json.loads(t1).get("has_actions"), "default_branch": json.loads(t1).get("default_branch"),
                      "branch_protections": json.loads(t2), "tag_protections": json.loads(t3)}
    sp = os.path.join(ev, "t1-rules%s-snap-%s.json" % ("-p2" if PHASE2 else "", stamp))
    with open(sp, "x") as f: json.dump(snap, f, indent=1)
    log("G1 snapshot written: %s (%d repos)" % (os.path.basename(sp), len(snap)))
    for full, (m, s, t) in PLAN.items():
        pre = snap[full]; rid = fpc.repo_id(full); db = pre["default_branch"]
        names = [r["rule_name"] for r in pre["branch_protections"]]
        if m is None and db not in names: raise SystemExit("%s: expected existing %s rule missing" % (full, db))
        if m is not None and db in names: raise SystemExit("%s: %s rule exists unexpectedly" % (full, db))
        if "**" in names: raise SystemExit("%s: ** already exists" % full)
        a = added[full] = {"branch": [], "tag": []}; errs = []
        want_b = ([(db, m)] if m else []) + [("**", s)]
        for rn, users in want_b:  # plain default-branch rule first, then the catch-all (G3)
            c, txt = api(tok, "POST", "/repos/%s/branch_protections" % full, branch_body(rn, users))
            if c == 201:
                bid = fpc.sql("SELECT id FROM protected_branch WHERE repo_id=%s AND branch_name=%s" % (rid, fpc.lit(rn)))
                a["branch"].append({"rule_name": rn, "id": int(bid)}); log("  %s POST branch rule %s -> 201 (db id %s)" % (full, rn, bid))
            else: errs.append("POST %s -> %s %s" % (rn, c, txt[:200])); break
        if t and not errs:
            c, txt = api(tok, "POST", "/repos/%s/tag_protections" % full, {"name_pattern": "*", "whitelist_usernames": t, "whitelist_teams": []})
            if c == 201: a["tag"].append({"name_pattern": "*", "id": json.loads(txt)["id"]}); log("  %s POST tag rule * -> 201 (id %s)" % (full, a["tag"][-1]["id"]))
            else: errs.append("POST tag * -> %s %s" % (c, txt[:200]))
        # G7 readback diff
        c2, t2 = api(tok, "GET", "/repos/%s/branch_protections" % full); c3, t3 = api(tok, "GET", "/repos/%s/tag_protections" % full)
        if (c2, c3) != (200, 200): errs.append("readback GET %s" % ((c2, c3),))
        else:
            bp, tp = json.loads(t2), json.loads(t3)
            newn = {x["rule_name"] for x in a["branch"]}
            if strip([r for r in bp if r["rule_name"] not in newn]) != strip(pre["branch_protections"]): errs.append("existing branch rules changed")
            for rn, users in want_b:
                r = [x for x in bp if x["rule_name"] == rn]
                if len(r) != 1: errs.append("rule %s count %d" % (rn, len(r))); continue
                errs += ["%s: %s" % (rn, d) for d in check_new(r[0], users)]
            newt = {x["id"] for x in a["tag"]}
            if strip([r for r in tp if r["id"] not in newt]) != strip(pre["tag_protections"]): errs.append("existing tag rules changed")
            if t:
                r = [x for x in tp if x["id"] in newt]
                if len(r) != 1 or r[0]["name_pattern"] != "*" or sorted(r[0].get("whitelist_usernames") or []) != sorted(t) or r[0].get("whitelist_teams"):
                    errs.append("tag rule diff %s" % r)
            allu = {u for r in bp for u in (r.get("push_whitelist_usernames") or [])} | {u for r in tp for u in (r.get("whitelist_usernames") or [])}
            if any(u.lower() in ("actions", "forgejo-actions", "gitea-actions") for u in allu): errs.append("actions bot listed")
            log("  %s readback: branch rules %s; tag rules %s" % (full, [(r["rule_name"], r.get("push_whitelist_usernames"), r.get("apply_to_admins")) for r in bp],
                                                                [(r["id"], r["name_pattern"], r.get("whitelist_usernames")) for r in tp]))
        if errs:  # G8
            bad_any = True; log("  %s DIFF NOT EMPTY: %s -> rollback" % (full, errs))
            for b in reversed(a["branch"]): log("  rollback DELETE branch rule %s -> %s" % (b["rule_name"], api(tok, "DELETE", "/repos/%s/branch_protections/%s" % (full, b["rule_name"].replace("*", "%2A")))[0]))
            for x in a["tag"]: log("  rollback DELETE tag rule %s -> %s" % (x["id"], api(tok, "DELETE", "/repos/%s/tag_protections/%s" % (full, x["id"]))[0]))
            results[full] = "rolled back"
        else:
            log("  %s readback diff: CLEAN" % full); results[full] = "clean"
    if PHASE2:
        for full, (wb, wt) in DONE2.items():  # G7 readback only
            c2, t2 = api(tok, "GET", "/repos/%s/branch_protections" % full); c3, t3 = api(tok, "GET", "/repos/%s/tag_protections" % full)
            errs = [] if (c2, c3) == (200, 200) else ["GET %s" % ((c2, c3),)]
            if not errs:
                bp, tp = json.loads(t2), json.loads(t3)
                if sorted(r["rule_name"] for r in bp) != sorted(n for n, _ in wb): errs.append("rule names %s" % [r["rule_name"] for r in bp])
                for n, u in wb:
                    errs += ["%s: %s" % (n, d) for r in bp if r["rule_name"] == n for d in check_new(r, u) if not d.startswith("deploy_keys")]
                if sorted((r["name_pattern"], tuple(sorted(r.get("whitelist_usernames") or []))) for r in tp) != sorted((n, tuple(sorted(u))) for n, u in wt): errs.append("tag rules %s" % tp)
            results[full] = "clean (readback only)" if not errs else "DIFF %s" % errs; bad_any = bad_any or bool(errs)
            log("  %s readback-only: %s" % (full, results[full]))
finally:
    fpc.sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % fpc.lit(name), write=True)
    fpc.sql("DELETE FROM access_token WHERE name=%s" % fpc.lit(name), write=True)
    log("G2 token rows left: %s; after delete GET /user -> HTTP %s" % (fpc.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpc.lit(name)), fpst.token_status(tok)))
    tok = None
    rp = os.path.join(ev, "t1-rules%s-rollback-%s.txt" % ("-p2" if PHASE2 else "", stamp))
    with open(rp, "x") as f:
        f.write("Rollback chg-2026-10-05-031 T1 rules %s (Heph). Branch rules: DELETE /api/v1/repos/<repo>/branch_protections/<rule_name> "
                "(url-encode * as %%2A); tag rules: DELETE /api/v1/repos/<repo>/tag_protections/<id>.\n" % stamp)
        for full, a in added.items():
            f.write("%s status=%s branch=%s tag=%s\n" % (full, results.get(full, "incomplete"), json.dumps(a["branch"]), json.dumps(a["tag"])))
    log("rollback file: %s" % os.path.basename(rp))
log("results: %s" % json.dumps(results))
sys.exit(1 if bad_any else 0)
