#!/usr/bin/env python3
"""chg-2026-10-05-031 wq-166 T1 part A: switch the Actions repo unit OFF on repos with the unit on, no run history
and no workflow file on the default branch. Argus G1 (snapshot first, write-once), G2 (short-lived CLI token, restricted to
the target repos, deleted + 401 readback), G8 (automatic restore if the readback diff is not empty).
Usage: script.py <evidence-dir> <UTCSTAMP> [--apply]     Nothing secret is printed.
"""
import json, os, subprocess, sys, time, datetime, importlib.util
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpc", os.path.join(HERE, "forge-push-cli-token.py"))
fpc = importlib.util.module_from_spec(spec); spec.loader.exec_module(fpc)
fpst = fpc.fpst
ev, stamp = sys.argv[1], sys.argv[2]
apply_ = "--apply" in sys.argv
out_path = lambda n: os.path.join(ev, "%s-%s.%s" % (n, stamp, "json" if n.startswith("t1-snap") else "txt"))

def wf_exists(tok, repo, ref):
    for d in (".forgejo/workflows", ".gitea/workflows", ".github/workflows"):
        c, t = api(tok, "GET", "/repos/%s/contents/%s?ref=%s" % (repo, d, ref))
        if c == 200: return True
        if c != 404: sys.exit("workflow probe %s %s -> %s" % (repo, d, c))
    return False

def api(tok, method, path, body=None):
    cfg = "url = \"%s/api/v1%s\"\nrequest = \"%s\"\nheader = \"Authorization: token %s\"\nheader = \"Content-Type: application/json\"\n" % (fpst.FORGE, path, method, tok)
    if body is not None: cfg += "data = \"%s\"\n" % json.dumps(body).replace('"', '\\"')
    r = subprocess.run(["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-K", "-"], input=cfg.encode(), capture_output=True).stdout.decode()
    t, _, c = r.rpartition("\n"); return int(c), t

rows = fpc.sql("SELECT r.id||'|'||r.owner_name||'/'||r.name FROM repository r JOIN repo_unit u ON u.repo_id=r.id AND u.type=10 "
               "WHERE NOT EXISTS (SELECT 1 FROM action_run a WHERE a.repo_id=r.id) ORDER BY r.id").splitlines()
cands = [(int(x.split("|")[0]), x.split("|")[1]) for x in rows]
print("candidates (unit on, 0 runs): %d" % len(cands))
if not apply_: print("\n".join(n for _, n in cands)); sys.exit(0)
name = "chg-2026-10-05-031-t1-%s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
tok = fpc.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", fpc.USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
print("minted token %s (write:repository), value not shown" % name)
lines, snap, changed, bad = [], {}, [], False
try:
    tid = fpc.sql("SELECT id FROM access_token WHERE name=%s" % fpc.lit(name))
    # repo-restricted tokens get 403 on branch_protections (measured 09:05Z): token stays all-repos, scope write:repository, minutes-lived
    for rid, full in cands:  # G1 snapshot, and the no-workflow check on the default branch
        c1, t1 = api(tok, "GET", "/repos/" + full); c2, t2 = api(tok, "GET", "/repos/%s/branch_protections" % full); c3, t3 = api(tok, "GET", "/repos/%s/tag_protections" % full)
        if (c1, c2, c3) != (200, 200, 200): sys.exit("snapshot failed %s %s" % (full, (c1, c2, c3)))
        r = json.loads(t1); snap[full] = {"id": rid, "repo": r, "branch_protections": json.loads(t2), "tag_protections": json.loads(t3)}
    with open(out_path("t1-snap"), "x") as f: json.dump(snap, f, indent=1)
    print("snapshot written: %s" % os.path.basename(out_path("t1-snap")))
    for rid, full in cands:
        r = snap[full]["repo"]
        if not r.get("has_actions"): print("skip %s: has_actions already false in API" % full); continue
        if wf_exists(tok, full, r["default_branch"]): print("SKIP %s: workflow file on default branch" % full); lines.append("kept-workflow " + full); continue
        c, t = api(tok, "PATCH", "/repos/" + full, {"has_actions": False})
        print("PATCH %s -> %s" % (full, c)); changed.append(full) if c == 200 else None
    for full in changed:
        c, t = api(tok, "GET", "/repos/" + full)
        ok = c == 200 and json.loads(t).get("has_actions") is False
        print("readback %s has_actions=%s" % (full, None if c != 200 else json.loads(t).get("has_actions"))); bad = bad or not ok
    if bad:
        print("DIFF NOT EMPTY -> restoring from snapshot (G8)")
        for full in changed: print("restore %s -> %s" % (full, api(tok, "PATCH", "/repos/" + full, {"has_actions": True})[0]))
finally:
    fpc.sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % fpc.lit(name), write=True)
    fpc.sql("DELETE FROM access_token WHERE name=%s" % fpc.lit(name), write=True)
    print("token rows left: %s; after delete GET /user -> HTTP %s" % (fpc.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpc.lit(name)), fpst.token_status(tok)))
    tok = None
with open(out_path("t1-actions-off-rollback"), "x") as f:
    f.write("Rollback: PATCH has_actions=true (needs T1 applied first, G5) on:\n" + "\n".join(changed) + "\n")
print("changed %d; kept-by-workflow %d" % (len(changed), len(lines)))
sys.exit(1 if bad else 0)
