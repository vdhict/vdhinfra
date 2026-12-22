#!/usr/bin/env python3
"""tsk-2026-12-20-501: alert when Flux's `deploy` branch lags `main`, or the promote workflow failed.

Flux follows branch `deploy`, which .github/workflows/flux-deploy-promote.yaml moves to main when kubernetes/,
infrastructure/ or .sourceignore changed (tsk-2026-12-20-147). If that workflow fails, only GitHub shows red and
every cluster deploy stops silently. This CronJob (observability, every 10 min) fails its Job when:
  LAG    main differs from the revision the GitRepository flux-system applied in a watched path (net file diff, so a
         change plus its revert is no lag), and the oldest main commit after the applied revision (author date, merge
         commits not counted) is older than MINUTES (default 30; a new commit does not reset the clock) or unknown;
  PROMOTE the newest completed run of flux-deploy-promote.yaml ended failure or timed_out.
A failed Job reaches the team route through FluxDeployLag (flux-alerts). Exit 0 in sync, 1 lag or failed promote,
2 cannot read GitHub or the cluster (same alert, "could not check").
LAG reads github.com itself (git refs of main, then compare/A...B.diff and .patch), not api.github.com: the
unauthenticated API allows 60 calls per hour for the whole home IP address, and other users of that address can use
them up. Only PROMOTE needs the API, 1 call per run. When that limit is used up the run prints "promote status not
read" and goes by LAG alone, which also catches a failed promote once a watched change is older than MINUTES. So a
used-up limit is no alert, and a check that cannot read LAG still fails its Job every run until it can.
Usage: flux-deploy-lag.py [--minutes N]   Env: REPO (default vdhict/vdhinfra)
"""
import datetime as dt
import email.utils
import json
import os
import re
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


def main_sha(refs):
    """info/refs advertisement (bytes) -> sha of refs/heads/main."""
    m = re.search(rb"([0-9a-f]{40}) refs/heads/main\n", refs)
    if not m:
        raise Fail("github refs: no refs/heads/main in the answer")
    return m.group(1).decode()


def watched_changed(diff):
    """Watched files in a git diff (bytes); a rename counts through its old name too."""
    if diff and not diff.startswith(b"diff --git "):
        raise Fail("github compare: the answer is not a diff")
    pairs = re.findall(r'^diff --git "?a/(.*?)"? "?b/(.*?)"?$', "\n".join(
        x.decode("utf-8", "replace") for x in re.findall(rb"^diff --git .*$", diff, re.M)), re.M)
    return [new for old, new in pairs if is_watched(new) or is_watched(old)]


def _mail_date(mail):
    m = re.search(rb"^Date: (.+)$", mail, re.M)
    if not m:
        return None
    return email.utils.parsedate_to_datetime(m.group(1).decode().strip()).astimezone(dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def oldest_date(patch):
    """compare .patch (bytes), oldest commit first -> date as ISO UTC of the oldest commit that touches a watched path
    (tsk-2026-12-21-901: a clock that started at a drain-spool commit under ops/ made a young kubernetes/ change look
    167 minutes old and failed the job of 2026-12-22 07:50). When no commit in the bytes read touches a watched path
    (patch cut off), the oldest commit overall, the strict choice. None when GitHub gives no patch: with more than
    about 250 commits in between it answers with an HTML page (measured 2026-12-21)."""
    if not patch.startswith(b"From "):
        return None
    mails = re.split(rb"(?m)^(?=From \S+ Mon Sep 17 00:00:00 2001$)", patch)
    mails = [m for m in mails if m.startswith(b"From ")]
    for mail in mails:
        if watched_changed(b"\n".join(re.findall(rb"(?m)^diff --git .*$", mail))):
            return _mail_date(mail)
    return _mail_date(mails[0]) if mails else None


def judge(status, changed, oldest_iso, last_run_conclusion, now, minutes=30.0):
    """Pure lag logic. status: identical, ahead (main is ahead) or diverged; changed: watched files that differ;
    oldest_iso: date of the oldest main commit after the applied revision, None if unknown. Returns a list of problem strings."""
    problems = []
    if status == "diverged":
        problems.append("LAG: applied revision is not an ancestor of main (status %s): history rewritten?" % status)
    elif changed and not oldest_iso:
        problems.append("LAG: %d watched file(s) differ from the applied revision (e.g. %s), age unknown: GitHub gives "
                        "no patch, probably more than 250 commits behind" % (len(changed), changed[0]))
    elif changed:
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


class RateLimited(Fail):
    pass


def fetch(url, limit=None, accept="*/*"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "flux-deploy-lag"})
    what = "github " + url.split("?")[0].split("github.com/", 1)[-1]
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read(limit)
    except urllib.error.HTTPError as e:
        left = e.headers.get("x-ratelimit-remaining")
        limited = e.code == 429 or (e.code == 403 and left == "0")
        raise (RateLimited if limited else Fail)("%s: HTTP %s (rate-limit remaining %s)" % (what, e.code, left))
    except Exception as e:
        raise Fail("%s: %s" % (what, type(e).__name__))


def compare(applied, repo):
    """(status, watched files, date of the oldest unapplied commit) of applied against main, without the API."""
    web = "https://github.com/" + repo
    main = main_sha(fetch(web + ".git/info/refs?service=git-upload-pack"))
    if main == applied:
        return "identical", [], None
    if fetch("%s/compare/%s...%s.diff" % (web, main, applied), limit=1):
        return "diverged", [], None  # the applied revision holds changes that main does not
    span = "%s/compare/%s...%s" % (web, applied, main)
    changed = watched_changed(fetch(span + ".diff"))
    return "ahead", changed, oldest_date(fetch(span + ".patch", limit=2 * 1024 * 1024)) if changed else None


def promote_conclusion(repo):
    """Conclusion of the last promote run; None when there is none or the API limit is used up."""
    try:
        return last_conclusion(json.loads(fetch(
            "https://api.github.com/repos/%s/actions/workflows/%s/runs?status=completed&per_page=5" % (repo, WORKFLOW),
            accept="application/vnd.github+json")).get("workflow_runs", []))
    except RateLimited as e:
        print("promote status not read, going by LAG alone: %s" % e)
        return None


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
        status, changed, oldest = compare(sha, repo)
        problems = judge(status, changed, oldest, promote_conclusion(repo), dt.datetime.now(dt.timezone.utc), minutes)
    except Fail as e:
        print("could not check: %s" % e)
        return 2
    print("applied %s vs main: %s, %d watched file(s) differ" % (sha[:8], status, len(changed)))
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
