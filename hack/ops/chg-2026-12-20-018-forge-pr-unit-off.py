#!/usr/bin/env python3
"""chg-2026-12-20-018 (tsk-2026-10-30-021 point 11, Heph): the read collaborator `pka-mini-read` can open a pull request
between two existing branches of a repo it only reads (Forgejo gives readers the PR unit). The forge has 0 pull requests
ever (measured), the team works with branch pushes and bundles, so the pull-request unit goes off on every repo where
pka-mini-read is a collaborator. Undo: --undo sets has_pull_requests back to true.

Route: short-lived admforgejo token minted by the Forgejo CLI (as chg-2026-11-04-006), deleted by SQL in a finally block
and proven dead (401). Readback per repo: API has_pull_requests, DB repo_unit rows, and a behaviour probe: a PR created
as pka-mini-read (Sudo header) must be refused after the change. A baseline probe before the change proves the hole
(one repo only; the probe PR is deleted again). Nothing secret is printed.
Usage: chg-2026-12-20-018-forge-pr-unit-off.py [--undo] [--baseline-only]
"""
import importlib.util
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("grant", os.path.join(HERE, "chg-2026-11-04-006-forge-read-passkey.py"))
grant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grant)
fpct = grant.fpct
READER = "pka-mini-read"
CHG = "chg-2026-12-20-018"


def api(tok, method, path, body=None, sudo=None):
    cfg = 'header = "Authorization: token %s"\nheader = "Content-Type: application/json"\n' % tok
    if sudo:
        cfg += 'header = "Sudo: %s"\n' % sudo
    if body is not None:
        cfg += "data = %s\n" % json.dumps(json.dumps(body))
    out = subprocess.run(["curl", "-sS", "-K", "-", "-X", method, "-w", "\n%{http_code}",
                          fpct.fpst.FORGE + "/api/v1" + path], input=cfg, capture_output=True, text=True, timeout=30).stdout
    raw, _, code = out.rpartition("\n")
    try:
        return int(code), json.loads(raw) if raw.strip() else None
    except ValueError:
        return int(code or 0), None


def repos():
    rows = fpct.sql("SELECT r.owner_name||'/'||r.name FROM collaboration c JOIN repository r ON r.id=c.repo_id "
                    "JOIN \"user\" u ON u.id=c.user_id WHERE u.lower_name=%s ORDER BY 1" % fpct.lit(READER))
    return [r for r in rows.splitlines() if r]


def probe_branch(repo):
    o, r = repo.lower().split("/", 1)
    return fpct.sql("SELECT b.name FROM branch b JOIN repository r ON r.id=b.repo_id WHERE lower(r.owner_name)=%s AND "
                    "r.lower_name=%s AND NOT b.is_deleted AND b.name<>'main' ORDER BY b.id DESC LIMIT 1" % (
                        fpct.lit(o), fpct.lit(r))).strip()


def probe_pr(tok, repo, branch):
    """Try to open a PR as pka-mini-read from branch to main. Returns (http, number or None)."""
    st, j = api(tok, "POST", "/repos/%s/pulls" % repo, {"head": branch, "base": "main", "title": "heph-probe (chg-2026-12-20-018)"},
                sudo=READER)
    return st, (j or {}).get("number") if isinstance(j, dict) else None


def main():
    undo, baseline_only = "--undo" in sys.argv, "--baseline-only" in sys.argv
    import datetime
    name = "%s-%s" % (CHG, datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S"))
    tok = fpct.kc("exec", "deploy/forgejo", "-c", "forgejo", "--", "forgejo", "admin", "user", "generate-access-token",
                  "--username", fpct.USER, "--token-name", name, "--scopes",
                  "write:repository,write:issue,write:admin,write:user", "--raw").strip()
    print("minted %s token %s, value not shown" % (fpct.USER, name))
    ok = True
    try:
        rs = repos()
        print("repos with %s as collaborator: %d" % (READER, len(rs)))
        if not undo:
            probe_repo = next((r for r in rs if probe_branch(r)), None)
            if probe_repo:
                br = probe_branch(probe_repo)
                st, n = probe_pr(tok, probe_repo, br)
                print("baseline probe %s %s->main as %s: HTTP %d (201 = reader can open a PR)" % (probe_repo, br, READER, st))
                if n:
                    print("probe PR #%s removed: HTTP %d" % (n, api(tok, "DELETE", "/repos/%s/issues/%s" % (probe_repo, n))[0]))
        if baseline_only:
            return
        for r in rs:
            before = (api(tok, "GET", "/repos/" + r)[1] or {}).get("has_pull_requests")
            st, _ = api(tok, "PATCH", "/repos/" + r, {"has_pull_requests": bool(undo)})
            after = (api(tok, "GET", "/repos/" + r)[1] or {}).get("has_pull_requests")
            units = fpct.sql("SELECT count(*) FROM repo_unit u JOIN repository x ON x.id=u.repo_id WHERE u.type=3 AND "
                             "lower(x.owner_name)||'/'||x.lower_name=%s" % fpct.lit(r.lower()))
            good = st == 200 and after == bool(undo) and units == ("1" if undo else "0")
            ok = ok and good
            print("%s has_pull_requests %s -> %s, repo_unit(pulls) rows %s, PATCH HTTP %d %s" % (r, before, after, units, st, "OK" if good else "FAIL"))
        if not undo:
            for r in rs:
                br = probe_branch(r)
                if not br:
                    print("%s: no second branch, behaviour probe skipped" % r)
                    continue
                st, n = probe_pr(tok, r, br)
                good = st in (403, 404) and not n
                ok = ok and good
                print("after probe %s %s->main as %s: HTTP %d %s" % (r, br, READER, st, "refused OK" if good else "NOT REFUSED"))
                if n:
                    api(tok, "DELETE", "/repos/%s/issues/%s" % (r, n))
    finally:
        fpct.sql("DELETE FROM access_token WHERE name=%s" % fpct.lit(name), write=True)
        print("token rows left: %s" % fpct.sql("SELECT count(*) FROM access_token WHERE name=%s" % fpct.lit(name)))
        print("token after delete: GET /api/v1/user -> HTTP %s" % fpct.fpst.token_status(tok))
        tok = None
    print("RESULT %s" % ("OK" if ok else "FAIL"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
