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
import re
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


def push(run, committed):
    """Push HEAD to main. True = pushed; False = queued (offline / remote unreachable). Stops on refusal (C3).
    committed: this run made the top commit (C3 drops exactly that one; queued commits are never dropped)."""
    for attempt in range(1, 6):
        p = git("push", "-q", "origin", "HEAD:refs/heads/main", check=False)
        if p.returncode == 0:
            print(f"opslog: pushed {git('rev-parse', '--short', 'HEAD').stdout.strip()} to main")
            return True
        remote = git("ls-remote", "origin", "refs/heads/main", check=False)
        if remote.returncode != 0:
            print("opslog: QUEUED (remote unreachable); pushed on the next online run")
            return False
        remote_sha = remote.stdout.split()[0] if remote.stdout.split() else ""
        if remote_sha == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
            # not behind: the hook or the server refused. C3: drop this run's commit, stop.
            sys.stderr.write(p.stderr[-800:])
            if committed:
                git("reset", "-q", "--hard", "HEAD~1")
            stop(4, "push refused (hook/server, not behind); this run's commit is dropped, the line is NOT recorded")
        sys.stderr.write(f"opslog: main moved (try {attempt}); rebuilding on origin/main\n")
        if not fetch():
            print("opslog: QUEUED (fetch failed); pushed on the next online run")
            return False
        rebuild(run if committed else None)
    stop(4, f"push failed 5 times; commit {git('rev-parse', '--short', 'HEAD').stdout.strip()} stays queued in {WT}")


# ── drain-spool (chg-2026-10-05-031 / chg-2026-10-24-002 follow-up, 2026-12-07) ────────────────────────────────
# Unattended writers on the Mini (vdhwslin01 waker, disk-guard team-trash) append ops/ops-shaped change lines to a
# SPOOL, never to a checkout: $OPSLOG_SPOOL/ops/changes.jsonl (default ~/.local/state/opslog-spool). The path ends in
# /ops/changes.jsonl because the pinned waker only accepts such a path, and it must ALWAYS exist (the waker opens it
# O_APPEND without O_CREAT). drain-spool:
#   1. claims the spool atomically: hard link spool -> pending-<ts>.jsonl, then rename a fresh empty file over the
#      spool name (the spool path never disappears; a writer that still holds the old inode writes into pending).
#   2. fetch + rebuild (C1), then appends every pending line that is not already in the log (exact-line dedupe, also
#      within the batch), after: JSON object, chg id already on main, actor (C4), term fence (ops/ops lint_event:
#      client + family lists, fail closed) and gitleaks on exactly the new lines (C2).
#   3. commits as the bot ("Atlas ops-log"), pushes via push() (C3/C5), then reads origin/main back: only when EVERY
#      pending line is on origin/main are the pending files moved to drained-<ts>.jsonl (mv, never rm).
#   On any failure the pending files stay and the next run retries them; a re-run is idempotent (dedupe).
#   wq-368: the root approval verifier (v3) also appends `approved`/`rejected` records here, into the user-owned inode
#   (it never creates the file) and re-sends a record until its write completed, so an exact duplicate is normal and
#   deduped. Its lines get the same checks as any other (chg on main, actor, term fence, gitleaks). A spool or
#   pending file that is a symlink or not owned by this user stops the drain (exit 6) with the spool kept.
#   drain-spool [--dry-run]     exit 0 drained/nothing to do, 4 queued/refused, 2 setup, 5 scan, 6 bad line, 7 actor.
SPOOL = os.environ.get("OPSLOG_SPOOL") or os.path.expanduser("~/.local/state/opslog-spool")
_CHG = re.compile(r"chg-\d{4}-\d{2}-\d{2}-\d{3}\Z", re.ASCII)


def _utc():
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _ensure_spool():
    d = os.path.join(SPOOL, "ops")
    os.makedirs(d, mode=0o700, exist_ok=True)
    f = os.path.join(d, "changes.jsonl")
    if not os.path.lexists(f):
        os.close(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    return d, f


def _own_regular(path):
    """wq-368: the root approval verifier appends into the spool too (it never creates it). Every spool file read or
    linked here must be a regular file, not a symlink, owned by this user; anything else stops with the spool kept."""
    import stat
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        stop(6, f"{os.path.basename(path)} in the spool is not a regular file owned by this user; spool kept")


def _claim(d, f):
    """Atomically move the spool's current content to a pending file; the spool name never disappears."""
    if os.path.getsize(f) == 0:
        return
    ts = _utc()
    pending = os.path.join(d, f"pending-{ts}.jsonl")
    os.link(f, pending)
    fresh = os.path.join(d, f".fresh-{ts}")
    os.close(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    os.rename(fresh, f)
    import time
    time.sleep(1)          # let an in-flight append on the old inode land in pending before it is read


def _term_fence(new):
    """ops/ops lint_event (client + family lists, fail closed) on every new record. Returns a reason or None."""
    import importlib.machinery
    import importlib.util
    try:
        sys.dont_write_bytecode = True     # no ops/__pycache__ in the worktree
        loader = importlib.machinery.SourceFileLoader("ops_lint", os.path.join(WT, "ops", "ops"))
        ops = importlib.util.module_from_spec(importlib.util.spec_from_loader("ops_lint", loader))
        loader.exec_module(ops)
    except Exception as e:
        return f"ops/ops not loadable ({type(e).__name__})"
    for i, line in enumerate(new, 1):
        try:
            ops.lint_event(json.loads(line))
        except SystemExit as e:
            return f"record {i}: term fence refused ({str(e.code)[:120] if not isinstance(e.code, int) else 'see stderr'})"
    return None


def drain_spool(args):
    dry = "--dry-run" in args
    d, f = _ensure_spool()
    _own_regular(f)
    if not dry:
        _claim(d, f)
    files = sorted(os.path.join(d, n) for n in os.listdir(d) if n.startswith("pending-") and n.endswith(".jsonl"))
    if dry and os.path.getsize(f):
        files.append(f)
    pending = []
    for pf in files:
        _own_regular(pf)
        with open(pf, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                if line.strip() and line + "\n" not in pending:
                    pending.append(line + "\n")
    if not pending:
        return 0
    if not os.path.exists(os.path.join(WT, ".git")):
        stop(2, f"no ops-log worktree at {WT}; spool kept")
    if git("status", "--porcelain", "--", *LOGS).stdout.strip():
        stop(2, f"uncommitted ops log lines in {WT}; spool kept")
    if not fetch():
        print(f"opslog: drain-spool offline; {len(pending)} line(s) kept in the spool")
        return 4
    rebuild()
    main_chg = show("refs/remotes/origin/main", LOGS[0])
    have = set(read(LOGS[0]).splitlines(keepends=True))
    new = [l for l in pending if l not in have]
    known = ids(main_chg) | ids(read(LOGS[0]))
    actors = set()
    for i, line in enumerate(new, 1):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            stop(6, f"spool record {i} is not JSON; spool kept")
        if not isinstance(e, dict) or not _CHG.match(str(e.get("chg", ""))) or not e.get("event") or not e.get("ts"):
            stop(6, f"spool record {i} is not a change event (chg/event/ts); spool kept")
        if e["chg"] not in known:
            stop(6, f"spool record {i}: {e['chg']} is not on main (the spool never allocates ids); spool kept")
        if not isinstance(e.get("actor"), str) or not e["actor"]:
            stop(7, f"spool record {i} has no actor; spool kept")
        actors.add(e["actor"])
    if new:
        why = _term_fence(new)
        if why:
            stop(5, f"{why}; spool kept, nothing committed")
        gl = shutil.which("gitleaks")
        cfg = os.path.join(WT, ".gitleaks.toml")
        if not gl or not os.path.exists(cfg):
            stop(5, "gitleaks or .gitleaks.toml missing (fail closed); spool kept")
        p = subprocess.run([gl, "stdin", "--redact", "--no-banner", "--log-level", "error", "--config", cfg,
                            "--report-format", "json", "--report-path", "-"],
                           input="".join(new), capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            try:
                rules = sorted({x.get("RuleID", "?") for x in json.loads(p.stdout or "[]")})
            except json.JSONDecodeError:
                rules = ["scan error"]
            stop(5, f"secret scan refused spool line(s) ({', '.join(rules) or 'scan error'}); spool kept, nothing committed")
    if dry:
        print(f"opslog: drain-spool DRY-RUN: {len(pending)} spool line(s), {len(new)} new, "
              f"{len(pending) - len(new)} already in the log; checks passed; nothing written")
        return 0
    run = {LOGS[0]: "".join(new), LOGS[1]: ""}
    if new:
        write(LOGS[0], read(LOGS[0]) + run[LOGS[0]])
        if show("HEAD", LOGS[0]) + run[LOGS[0]] != read(LOGS[0]):
            git("checkout", "-q", "HEAD", "--", LOGS[0])
            stop(6, "append check failed; restored, spool kept")
        git("add", "--", LOGS[0])
        RUN_MSG[0] = (f"ops(log): drain-spool {len(new)} line(s) {' '.join(sorted(ids(run[LOGS[0]])))} "
                      f"actor={','.join(sorted(actors))}")
        git("commit", "-q", "-m", RUN_MSG[0], "--", LOGS[0], bot=True)
    if git("rev-parse", "HEAD").stdout.strip() != git("rev-parse", "refs/remotes/origin/main").stdout.strip():
        if not push(run if new else None, committed=bool(new)):
            print(f"opslog: drain-spool queued; {len(pending)} line(s) kept in the spool")
            return 4
    if not fetch():
        print("opslog: drain-spool readback fetch failed; spool kept (next run dedupes)")
        return 4
    on_main = set(show("refs/remotes/origin/main", LOGS[0]).splitlines(keepends=True))
    missing = [l for l in pending if l not in on_main]
    if missing:
        stop(4, f"readback: {len(missing)} spool line(s) not on origin/main; spool kept")
    ts = _utc()
    for n, pf in enumerate(files):
        os.rename(pf, os.path.join(d, f"drained-{ts}-{n}.jsonl"))
    print(f"opslog: drain-spool {len(new)} new line(s) on main ({len(pending) - len(new)} were there already); "
          f"{len(files)} pending file(s) moved to drained-{ts}-*")
    return 0


def main():
    args = sys.argv[1:]
    if args[:1] == ["drain-spool"]:
        return drain_spool(args[1:])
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
    push(run, committed=True)   # queued = exit 0, as before (C5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
