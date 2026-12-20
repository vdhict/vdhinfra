#!/usr/bin/env python3
"""tsk-2026-12-20-501: alert when Flux's `deploy` branch lags `main`, or the promote workflow failed.

Flux follows branch `deploy`, which .github/workflows/flux-deploy-promote.yaml moves to main when kubernetes/,
infrastructure/ or .sourceignore changed (tsk-2026-12-20-147). If that workflow fails, only GitHub shows red and
every cluster deploy stops silently. This CronJob (observability, every 10 min) fails its Job when:
  LAG    main differs from the revision the GitRepository flux-system applied in a watched path (net file diff, so a
         change plus its revert is no lag), and the oldest main commit after the applied revision is older than MINUTES
         (default 30; a new commit does not reset the clock);
  PROMOTE the newest completed run of flux-deploy-promote.yaml ended failure or timed_out.
A failed Job reaches the team route through FluxDeployLag (flux-alerts). Exit 0 in sync, 1 lag or failed promote,
2 cannot read GitHub or the cluster (same alert, "could not check"). Unauthenticated GitHub API (public repo):
2 to 4 calls per run, at most 24 per hour of the 60 allowed; a low x-ratelimit-remaining is reported as exit 2.
Usage: flux-deploy-lag.py [--minutes N]   Env: REPO (default vdhict/vdhinfra)
"""
import datetime as dt
import json
import os
import ssl
import sys
import urllib.error
import urllib.request

WATCH = ("kubernetes", "infrastructure", ".sourceignore")
WORKFLOW = "flux-deploy-promote.yaml"
BAD_RUN = {"failure", "timed_out"}


def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def applied_sha(revision):
    """GitRepository artifact revision 'refs/heads/deploy@sha1:abc' -> 'abc'."""
    return revision.rsplit(":", 1)[-1] if revision else ""


def is_watched(path):
    return path == ".sourceignore" or any(path.startswith(w + "/") for w in WATCH if w != ".sourceignore")


def watched_changed(files):
    """files: compare API file entries; a rename counts through its old name too."""
    return [f["filename"] for f in files if is_watched(f["filename"]) or is_watched(f.get("previous_filename", ""))]


def judge(status, changed, oldest_iso, last_run_conclusion, now, minutes=30.0):
    """Pure lag logic. status: compare(applied...main) status; changed: watched files that differ; oldest_iso: date of
    the oldest main commit after the applied revision. Returns a list of problem strings."""
    problems = []
    if status in ("behind", "diverged"):
        problems.append("LAG: applied revision is not an ancestor of main (status %s): history rewritten?" % status)
    elif changed and oldest_iso:
        age = (now - parse_ts(oldest_iso)).total_seconds() / 60
        if age > minutes:
            problems.append("LAG: %d watched file(s) differ from the applied revision (e.g. %s), %d min since the "
                            "oldest unapplied main commit" % (len(changed), changed[0], age))
    if last_run_conclusion in BAD_RUN:
        problems.append("PROMOTE: last completed %s run ended %s" % (WORKFLOW, last_run_conclusion))
    return problems


def last_conclusion(runs):
    """Newest completed run whose conclusion is not cancelled or skipped (API returns newest first)."""
    for r in runs:
        if r.get("conclusion") not in (None, "cancelled", "skipped", "neutral"):
            return r["conclusion"]
    return None


class Fail(Exception):
    pass


def gh(path, repo):
    req = urllib.request.Request("https://api.github.com/repos/%s/%s" % (repo, path),
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "flux-deploy-lag"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            left = r.headers.get("x-ratelimit-remaining")
            body = json.load(r)
    except urllib.error.HTTPError as e:
        raise Fail("github %s: HTTP %s (rate-limit remaining %s)" % (path.split("?")[0], e.code,
                                                                    e.headers.get("x-ratelimit-remaining")))
    except Exception as e:
        raise Fail("github %s: %s" % (path.split("?")[0], type(e).__name__))
    if left is not None and int(left) < 5:
        raise Fail("github rate limit nearly used up (remaining %s)" % left)
    return body


def cluster_revision():
    sa = "/var/run/secrets/kubernetes.io/serviceaccount"
    try:
        token = open(sa + "/token").read()
        ctx = ssl.create_default_context(cafile=sa + "/ca.crt")
        req = urllib.request.Request(
            "https://kubernetes.default.svc/apis/source.toolkit.fluxcd.io/v1/namespaces/flux-system/gitrepositories/flux-system",
            headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
            return json.load(r).get("status", {}).get("artifact", {}).get("revision", "")
    except Exception as e:
        raise Fail("cluster: cannot read GitRepository flux-system: %s" % type(e).__name__)


def main(argv):
    minutes = float(argv[argv.index("--minutes") + 1]) if "--minutes" in argv else 30.0
    repo = os.environ.get("REPO", "vdhict/vdhinfra")
    try:
        rev = cluster_revision()
        sha = applied_sha(rev)
        if not sha:
            raise Fail("cluster: GitRepository has no artifact revision")
        status, changed, oldest = "identical", [], None
        for page in (1, 2, 3):
            cmp = gh("compare/%s...main?per_page=100&page=%d" % (sha, page), repo)
            status = cmp.get("status")
            commits = cmp.get("commits") or []
            oldest = commits[0]["commit"]["committer"]["date"] if commits else None
            files = cmp.get("files") or []
            changed += watched_changed(files)
            if changed or len(files) < 100:
                break
        runs = gh("actions/workflows/%s/runs?status=completed&per_page=5" % WORKFLOW, repo).get("workflow_runs", [])
        problems = judge(status, changed, oldest, last_conclusion(runs), dt.datetime.now(dt.timezone.utc), minutes)
    except Fail as e:
        print("could not check: %s" % e)
        return 2
    print("applied %s vs main: %s, %d watched file(s) differ" % (sha[:8], status, len(changed)))
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
