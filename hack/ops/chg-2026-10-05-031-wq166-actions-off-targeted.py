#!/usr/bin/env python3
"""chg-2026-10-05-031 wq-166 (wq-289 triage): switch the Actions repo unit OFF on a FIXED list of repos that have
workflows but no T2/T3 yet (Argus run278 "before any further CI run"). Same guard rails as
chg-2026-10-05-031-t1-actions-off.py: snapshot first (write-once), short-lived write:repository CLI token for admforgejo,
deleted + 401 readback, automatic restore if the readback is not has_actions=false. No delete, no push, no git ref touched.
Usage: script.py <evidence-dir> <UTCSTAMP> [--apply]     Nothing secret is printed.
Rollback: PATCH has_actions=true on the same repos (listed in the rollback file).
"""
import json, os, subprocess, sys, datetime, importlib.util
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fpc", os.path.join(HERE, "forge-push-cli-token.py"))
fpc = importlib.util.module_from_spec(spec); spec.loader.exec_module(fpc)
fpst = fpc.fpst
TARGETS = ["VDHICT/print3d", "VDHICT/secure-access-mobile-app"]
ev, stamp = sys.argv[1], sys.argv[2]
apply_ = "--apply" in sys.argv
out = lambda n, ext="txt": os.path.join(ev, "%s-%s.%s" % (n, stamp, ext))


def api(tok, method, path, body=None):
    cfg = "url = \"%s/api/v1%s\"\nrequest = \"%s\"\nheader = \"Authorization: token %s\"\nheader = \"Content-Type: application/json\"\n" % (fpst.FORGE, path, method, tok)
    if body is not None: cfg += "data = \"%s\"\n" % json.dumps(body).replace('"', '\\"')
    r = subprocess.run(["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-K", "-"], input=cfg.encode(), capture_output=True).stdout.decode()
    t, _, c = r.rpartition("\n"); return int(c), t


def db_state(full):
    o, n = full.lower().split("/", 1)
    rid = fpc.sql("SELECT id FROM repository WHERE lower(owner_name)=%s AND lower_name=%s" % (fpc.lit(o), fpc.lit(n)))
    if not rid: sys.exit("repo not found: %s" % full)
    unit = fpc.sql("SELECT count(*) FROM repo_unit WHERE repo_id=%s AND type=10" % rid)
    runs = fpc.sql("SELECT count(*)||' total, '||count(*) FILTER (WHERE status IN (5,6,7))||' waiting/running/blocked, last '||"
                   "coalesce(to_char(to_timestamp(max(created)) AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'),'-') FROM action_run WHERE repo_id=%s" % rid)
    return rid, unit, runs


print("targets: %s" % ", ".join(TARGETS))
for full in TARGETS:
    rid, unit, runs = db_state(full)
    print("pre  %s id=%s actions_unit_rows=%s runs: %s" % (full, rid, unit, runs))
if not apply_:
    print("DRY RUN: no token minted, nothing written"); sys.exit(0)

name = "chg-2026-10-05-031-wq166-off-%s" % datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
tok = fpc.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
             "--username", fpc.USER, "--token-name", name, "--scopes", "write:repository", "--raw").strip()
print("minted token %s (write:repository), value not shown" % name)
snap, changed, bad = {}, [], False
try:
    for full in TARGETS:
        c, t = api(tok, "GET", "/repos/" + full)
        if c != 200: sys.exit("snapshot failed %s -> %s" % (full, c))
        snap[full] = json.loads(t)
    with open(out("wq166-actions-off-snap", "json"), "x") as f: json.dump(snap, f, indent=1)
    print("snapshot written: %s" % os.path.basename(out("wq166-actions-off-snap", "json")))
    for full in TARGETS:
        if snap[full].get("has_actions") is False: print("skip %s: has_actions already false" % full); continue
        c, _ = api(tok, "PATCH", "/repos/" + full, {"has_actions": False})
        print("PATCH %s has_actions=false -> %s" % (full, c))
        if c == 200: changed.append(full)
        else: bad = True
    for full in TARGETS:
        c, t = api(tok, "GET", "/repos/" + full)
        v = json.loads(t).get("has_actions") if c == 200 else None
        print("readback API %s has_actions=%s" % (full, v)); bad = bad or v is not False
    if bad:
        print("READBACK NOT CLEAN -> restoring from snapshot")
        for full in changed: print("restore %s -> %s" % (full, api(tok, "PATCH", "/repos/" + full, {"has_actions": True})[0]))
finally:
    fpc.sql("DELETE FROM access_token_resource_repo WHERE token_id IN (SELECT id FROM access_token WHERE name=%s)" % fpc.lit(name), write=True)
    fpc.sql("DELETE FROM access_token WHERE name=%s" % fpc.lit(name), write=True)
    print("token rows left: %s; after delete GET /user -> HTTP %s" % (fpc.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpc.lit(name)), fpst.token_status(tok)))
    tok = None
for full in TARGETS:
    rid, unit, runs = db_state(full)
    print("post %s id=%s actions_unit_rows=%s runs: %s" % (full, rid, unit, runs))
with open(out("wq166-actions-off-rollback"), "x") as f:
    f.write("Rollback: PATCH /repos/<repo> {\"has_actions\": true} on:\n" + "\n".join(changed) + "\n")
print("changed %d; result %s" % (len(changed), "FAIL (restored)" if bad else "PASS"))
sys.exit(1 if bad else 0)
