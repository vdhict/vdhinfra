#!/usr/bin/env python3
"""wq-342: the only workstation write route for ops/changes.jsonl and ops/incidents.jsonl.

Runs ops/ops in a dedicated worktree that sits detached on origin/main, then commits and pushes the appended
lines to main. Called through hack/ops/opslog.sh. Argus conditions (argus-opslog-20261206T085037Z):
  C1  never rely on a merge: local lines are re-appended onto origin/main ("rebuild"), and the result is checked
      to be EXACTLY origin/main's log + this worktree's own lines; anything else stops (a line removed or
      redacted on main can never come back).
  C2  gitleaks (stdin, repo .gitleaks.toml) on this run's added lines before the commit; a hit or a missing gitleaks refuses
      and restores the logs.
  C3  a push refusal that is not "behind" (hook, permission) stops at once and drops this run's commit.
  C4  commits carry the bot name (OPSLOG_BOT_NAME, default "Atlas ops-log", mail from git config); every
      appended record must carry an actor.
  C5  offline: event lines without a new id are committed locally (the commit is the queue) and pushed by the
      next run; `change new` / `incident new` still need a fetch first (ops/ops _sync_guard).
Exit codes: 0 ok/queued, 2 setup, 3 id taken on main, 4 push refused, 5 secret scan, 6 not append-only, 7 actor.
Env: OPSLOG_WT, OPSLOG_NOPUSH=1 (commit only), OPSLOG_BOT_NAME.
"""
import json
import os
import shutil
import subprocess
import sys

WT = os.environ.get("OPSLOG_WT") or os.path.expanduser("~/Code/homelab-migration/vdhinfra-opslog")
LOGS = ("ops/changes.jsonl", "ops/incidents.jsonl")
BOT = os.environ.get("OPSLOG_BOT_NAME", "Atlas ops-log")


def stop(code, msg):
    sys.stderr.write(f"opslog: STOP: {msg}\n")
    sys.exit(code)


def git(*a, check=True, bot=False):
    env = dict(os.environ)
    if bot:
        env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = BOT
    p = subprocess.run(["git", "-C", WT, *a], capture_output=True, text=True, env=env, timeout=120)
    if check and p.returncode:
        stop(2, f"git {a[0]} failed: {p.stderr.strip()[-300:]}")
    return p


def show(rev, f):
    p = git("show", f"{rev}:{f}", check=False)
    return p.stdout if p.returncode == 0 else ""


def read(f):
    path = os.path.join(WT, f)
    return open(path, encoding="utf-8").read() if os.path.exists(path) else ""


def write(f, text):
    with open(os.path.join(WT, f), "w", encoding="utf-8") as fh:
        fh.write(text)


def ids(text):
    out = set()
    for line in text.splitlines():
        if line.strip():
            e = json.loads(line)
            out.add(e.get("chg") or e.get("inc"))
    return out


def fetch():
    return git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main", check=False).returncode == 0


def own_lines():
    """Lines this worktree added since it last sat on origin/main: {file: text}. Must be pure appends."""
    base = git("merge-base", "HEAD", "refs/remotes/origin/main").stdout.strip()
    own = {}
    for f in LOGS:
        b, h = show(base, f), show("HEAD", f)
        if not h.startswith(b):
            stop(6, f"{f}: local history is not append-only on top of origin/main; nothing pushed")
        own[f] = h[len(b):]
    return base, own


def rebuild(run=None):
    """C1: put own lines (queued commits, then this run's commit) on top of origin/main and verify exactly."""
    base, own = own_lines()
    main = {f: show("refs/remotes/origin/main", f) for f in LOGS}
    if git("rev-parse", "HEAD").stdout.strip() == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
        return
    run = run or {f: "" for f in LOGS}
    queued = {}
    for f in LOGS:
        if not own[f].endswith(run[f]):
            stop(6, f"{f}: this run's lines are not the tail of the local lines")
        queued[f] = own[f][:len(own[f]) - len(run[f])]
    base_ids = set().union(*(ids(show(base, f)) for f in LOGS))
    new_ids = set().union(*(ids(own[f]) for f in LOGS)) - base_ids
    taken = sorted(i for i in new_ids if i in set().union(*(ids(main[f]) for f in LOGS)))
    if taken:
        stop(3, f"id(s) {' '.join(taken)} were taken on main meanwhile; run "
                f"'git -C {WT} reset --hard origin/main' and redo the ops/ops call")
    git("checkout", "-q", "--detach", "refs/remotes/origin/main")
    for part, msg in ((queued, "ops(log): queued lines (opslog rebuild)"), (run, None)):
        if not any(part.values()):
            continue
        for f in LOGS:
            write(f, read(f) + part[f])
        git("add", "--", *LOGS)
        git("commit", "-q", "-m", msg or RUN_MSG[0], "--", *LOGS, bot=True)
    for f in LOGS:   # exact check, from git, not from our variables' history
        if show("HEAD", f) != main[f] + queued[f] + run[f]:
            stop(6, f"{f}: rebuilt log is not origin/main + own lines; nothing pushed")


RUN_MSG = ["ops(log)"]


def main():
    args = sys.argv[1:]
    if not os.path.exists(os.path.join(WT, ".git")):
        stop(2, f"no ops-log worktree at {WT} (setup: git -C <repo> worktree add --detach {WT} origin/main)")
    if git("status", "--porcelain", "--", *LOGS).stdout.strip():
        stop(2, f"uncommitted ops log lines in {WT}; commit or restore them first")
    new_id = args[:2] in (["change", "new"], ["incident", "new"])
    online = fetch()
    if online:
        rebuild()
    elif new_id:
        stop(2, "offline: a new id is only allocated after a fetch of origin/main")
    pre = {f: read(f) for f in LOGS}
    env = dict(os.environ)
    if not online:
        env["OPS_ID_SYNC"] = "0"   # only reached for event commands, which allocate no id
    rc = subprocess.run([sys.executable, os.path.join(WT, "ops", "ops"), *args], env=env).returncode
    if rc:
        sys.exit(rc)
    post = {f: read(f) for f in LOGS}
    if post == pre:
        return 0                                    # read-only command
    run = {}
    for f in LOGS:
        if not post[f].startswith(pre[f]):
            for g in LOGS:
                write(g, pre[g])
            stop(6, f"{f}: ops/ops changed existing lines; restored")
        run[f] = post[f][len(pre[f]):]
    actors = set()
    for f in LOGS:
        for line in run[f].splitlines():
            a = json.loads(line).get("actor")
            if not a:
                for g in LOGS:
                    write(g, pre[g])
                stop(7, "a record without actor; restored, nothing committed")
            actors.add(a)
    # C2: secret scan on exactly the staged lines
    git("add", "--", *LOGS)
    gl = shutil.which("gitleaks")
    cfg = os.path.join(WT, ".gitleaks.toml")
    if not gl or not os.path.exists(cfg):
        git("reset", "-q", "--", *LOGS)
        for f in LOGS:
            write(f, pre[f])
        stop(5, "gitleaks or .gitleaks.toml missing (fail closed); restored, nothing committed")
    # stdin, not the file: the repo config allowlists the ops/changes.jsonl PATH (posture-scan FP loop), so a
    # path-based scan would pass anything. Only this run's added lines go in; the regex allowlist still applies.
    added = "".join(run.values())
    p = subprocess.run([gl, "stdin", "--redact", "--no-banner", "--log-level", "error", "--config", cfg,
                        "--report-format", "json", "--report-path", "-"],
                       input=added, capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        try:
            rules = sorted({x.get("RuleID", "?") for x in json.loads(p.stdout or "[]")})
        except json.JSONDecodeError:
            rules = ["scan error"]
        git("reset", "-q", "--", *LOGS)
        for f in LOGS:
            write(f, pre[f])
        stop(5, f"secret scan refused the new line(s) ({', '.join(rules) or 'scan error'}); restored, nothing committed")
    new_ids = sorted(ids("".join(run.values())))
    RUN_MSG[0] = f"ops(log): {' '.join(args[:2])} {' '.join(new_ids)} actor={','.join(sorted(actors))}"
    git("commit", "-q", "-m", RUN_MSG[0], "--", *LOGS, bot=True)
    if os.environ.get("OPSLOG_NOPUSH") == "1" or not online:
        print(f"opslog: QUEUED {git('rev-parse', '--short', 'HEAD').stdout.strip()} (pushed on the next online run)")
        return 0
    for attempt in range(1, 6):
        p = git("push", "-q", "origin", "HEAD:refs/heads/main", check=False)
        if p.returncode == 0:
            print(f"opslog: pushed {git('rev-parse', '--short', 'HEAD').stdout.strip()} to main")
            return 0
        remote = git("ls-remote", "origin", "refs/heads/main", check=False)
        if remote.returncode != 0:
            print("opslog: QUEUED (remote unreachable); pushed on the next online run")
            return 0
        remote_sha = remote.stdout.split()[0] if remote.stdout.split() else ""
        if remote_sha == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
            # not behind: the hook or the server refused. C3: drop this run's commit, stop.
            sys.stderr.write(p.stderr[-800:])
            git("reset", "-q", "--hard", "HEAD~1")
            stop(4, "push refused (hook/server, not behind); this run's commit is dropped, the line is NOT recorded")
        sys.stderr.write(f"opslog: main moved (try {attempt}); rebuilding on origin/main\n")
        if not fetch():
            print("opslog: QUEUED (fetch failed); pushed on the next online run")
            return 0
        rebuild(run)
    stop(4, f"push failed 5 times; commit {git('rev-parse', '--short', 'HEAD').stdout.strip()} stays queued in {WT}")


if __name__ == "__main__":
    sys.exit(main())
