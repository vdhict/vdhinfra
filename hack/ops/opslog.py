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
      next run. `change new` gets a number from the offline series 800-899 (ops/ops next_id): three digits, so every
      reader's pattern accepts it, and never used by the online series, which steps over it. `incident new` still
      needs a fetch first (ops/ops _sync_guard). A git connection that hangs counts as offline.
Subcommands: drain-spool, flush (push queued commits).
Exit codes: 0 ok/queued, 2 setup, 3 unused since 2026-12-20 (a taken id is renumbered), 4 push refused, 5 secret scan, 6 not append-only, 7 actor,
8 drain-spool went well but a read copy was not refreshed.
  C6  push credential: the plain push (keychain / credential helper) is tried first; when it fails for lack of a
      usable credential (no keychain in an ssh/launchd/cron context) the push is retried once with a short-lived
      GitHub App installation token minted in memory (same route as hack/ops/gh-app-push.sh, via
      GIT_CONFIG_* env so the token is in no argv and in no output). The GitHub token itself is never touched. With no
      credential at all the commit stays queued (never dropped) and the next run, `opslog.sh flush` or the drain job
      pushes it. A refusal that is not a credential problem (hook, branch rule) still drops the commit (C3).
Read copy: with a separate data checkout, every run ends by putting the committed changes, incidents and cmdb as plain
read-only files in the ops/ directories named in OPS_READ_COPY, for readers that need a plain file at a fixed path.
Such a directory lies outside every git checkout; one inside is refused (see _in_checkout). drain-spool first
fetches the data checkout, so lines from other writers arrive too. See read_copy().
Env: OPS_READ_COPY (ops/ directories outside git, separated by ":"; default none; needs OPS_DATA_DIR);
OPS_DATA_DIR (the ops/ directory of a separate data checkout, detached on its origin/main; default
OPSLOG_WT/ops: code and data in one checkout), OPSLOG_NET_TIMEOUT (seconds per git network call, default 120);
OPSLOG_WT, OPSLOG_NOPUSH=1 (commit only), OPSLOG_BOT_NAME; GH_APP_ID, GH_APP_INSTALLATION_ID,
GH_APP_PRIVATE_KEY_FILE (else read from the gh-app-refresh LaunchAgent plist, OPSLOG_GH_APP_PLIST);
OPSLOG_APP_TOKEN_CMD (test hook: a command whose stdout is the token).
"""
import base64
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter

WT = os.environ.get("OPSLOG_WT") or os.path.expanduser("~/Code/homelab-migration/vdhinfra-opslog")
# The checkout that holds the logs. Code (ops/ops, .gitleaks.toml) always comes from WT.
DATA = os.path.dirname(os.path.abspath(os.environ["OPS_DATA_DIR"])) if os.environ.get("OPS_DATA_DIR") else WT
LOGS = ("ops/changes.jsonl", "ops/incidents.jsonl")
COPIED = (*LOGS, "ops/cmdb.yaml")
READ_COPY = [d for d in os.environ.get("OPS_READ_COPY", "").split(":") if d]
TMP_PREFIX = ".opslog-copy-"      # also in .gitignore
STAMP = ".read-copy-ok"           # written after a drain that fetched and placed every copy; hack/ops/read-copy-check.py ages it
OFFLINE = range(800, 900)   # keep equal to OFFLINE_IDS in ops/ops
NET = ("fetch", "push", "ls-remote")
TIMED_OUT = 124
BOT = os.environ.get("OPSLOG_BOT_NAME", "Atlas ops-log")


def stop(code, msg):
    sys.stderr.write(f"opslog: STOP: {msg}\n")
    sys.exit(code)


def check_setup():
    if not os.path.exists(os.path.join(WT, ".git")):
        stop(2, f"no ops-log worktree at {WT} (setup: git -C <repo> worktree add --detach {WT} origin/main)")
    if DATA != WT:
        if os.path.basename(os.path.abspath(os.environ["OPS_DATA_DIR"])) != "ops":
            stop(2, "OPS_DATA_DIR must be the ops/ directory of the data checkout")
        if not os.path.exists(os.path.join(DATA, ".git")):
            stop(2, f"OPS_DATA_DIR: no git checkout at {DATA}")


def _net_timeout():
    try:
        return max(1, int(os.environ.get("OPSLOG_NET_TIMEOUT", "120")))
    except ValueError:
        return 120


def _ssh_env(env):
    """Short ssh limits, so a dead host is offline within seconds. Appended to the configured ssh command: ssh takes
    the first value of an option, so a limit set there (or a wrapper that is not ssh itself) stays as it is."""
    cmd = env.get("GIT_SSH_COMMAND")
    if not cmd:
        q = subprocess.run(["git", "-C", DATA, "config", "core.sshCommand"], capture_output=True, text=True, env=env,
                           timeout=20)
        cmd = q.stdout.strip()
        if not cmd and env.get("GIT_SSH"):
            return {}
        cmd = cmd or "ssh"
    if os.path.basename(cmd.split()[0]) != "ssh":
        return {}
    return {"GIT_SSH_COMMAND": f"{cmd} -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=3"}


def _run_net(argv, env):
    """A network git call with a limit; a hang gives rc 124 instead of an exception. Own process group: git's ssh or
    https child goes too, and SIGTERM first lets git remove its lock files."""
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                         start_new_session=True)

    def end(sig):
        try:
            os.killpg(p.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
    limit = _net_timeout()
    try:
        out, err = p.communicate(timeout=limit)
        return subprocess.CompletedProcess(argv, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        end(signal.SIGTERM)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        end(signal.SIGKILL)
        p.wait()
        p.stdout.close()
        p.stderr.close()
        return subprocess.CompletedProcess(argv, TIMED_OUT, "", f"no answer within {limit} s")
    except BaseException:
        end(signal.SIGTERM)
        raise


def git(*a, check=True, bot=False, extra_env=None):
    env = dict(os.environ)
    env["LC_ALL"] = "C"                # stable English git messages (C6 classifies them)
    env["GIT_TERMINAL_PROMPT"] = "0"   # never hang on a credential prompt in a non-interactive context
    env.update(extra_env or {})
    if bot:
        env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = BOT
    if a[0] in NET:
        env.update(_ssh_env(env))
        p = _run_net(["git", "-C", DATA, *a], env)
    else:
        p = subprocess.run(["git", "-C", DATA, *a], capture_output=True, text=True, env=env, timeout=120)
    if check and p.returncode:
        stop(2, f"git {a[0]} failed: {p.stderr.strip()[-300:]}")
    return p


def show(rev, f):
    p = git("show", f"{rev}:{f}", check=False)
    return p.stdout if p.returncode == 0 else ""


def read(f):
    path = os.path.join(DATA, f)
    return open(path, encoding="utf-8").read() if os.path.exists(path) else ""


def write(f, text):
    with open(os.path.join(DATA, f), "w", encoding="utf-8") as fh:
        fh.write(text)


def ids(text):
    out = set()
    for line in text.splitlines():
        if line.strip():
            e = json.loads(line)
            out.add(e.get("chg") or e.get("inc"))
    return out


def fetch():
    p = git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main", check=False)
    if p.returncode:   # say why, so a wrong key or address is not mistaken for an outage
        why = _scrub(p.stderr).strip().splitlines()
        sys.stderr.write(f"opslog: fetch failed, treated as offline: {why[0][:200] if why else p.returncode}\n")
    return p.returncode == 0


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


def _drop_landed(base, main, queued, run):
    """Take out own lines that are already on main, literally: a push that timed out can land after a rebuild made a
    new commit of the same lines. Counted per copy, and only against lines main gained since base, so an equal line
    that was there before, or a second equal line of our own, stays. Changes queued and run in place."""
    for f in LOGS:
        gained = Counter(main[f].splitlines(keepends=True))
        gained.subtract(show(base, f).splitlines(keepends=True))
        for part in (queued, run):      # queued lines come first in the log, so they landed first
            keep = []
            for ln in part[f].splitlines(keepends=True):
                if ln.strip() and gained[ln] > 0:
                    gained[ln] -= 1
                else:
                    keep.append(ln)
            part[f] = "".join(keep)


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
    _drop_landed(base, main, queued, run)       # before renumbering: a landed id is ours, not taken by another
    own = {f: queued[f] + run[f] for f in LOGS}
    base_ids = set().union(*(ids(show(base, f)) for f in LOGS))
    new_ids = set().union(*(ids(own[f]) for f in LOGS)) - base_ids
    main_ids = set().union(*(ids(main[f]) for f in LOGS))
    created = set()   # ids this side allocated (first own line is a creation event); event-only lines on others stay
    for f in LOGS:
        for ln in own[f].splitlines():
            if ln.strip():
                e = json.loads(ln)
                if e.get("event") in ("requested", "opened"):
                    created.add(e.get("chg") or e.get("inc"))
    taken = sorted(i for i in new_ids if i in main_ids and i in created)
    if taken:
        # tsk-2026-12-20-148: another writer got the same number first. Renumber this side's new ids on top of
        # main (next free per prefix and day, over main + own) instead of stopping; nothing on main is touched.
        used = main_ids | new_ids
        for old in taken:
            pre = old.rpartition("-")[0]
            nums = [int(i.rpartition("-")[2]) for i in used if i.rpartition("-")[0] == pre]
            if pre.startswith("chg-"):   # stay in the series the number came from (ops/ops next_id)
                off = int(old.rpartition("-")[2]) in OFFLINE
                n = max([x for x in nums if (x in OFFLINE) == off] or [0]) + 1
                if off and n not in OFFLINE:
                    stop(6, f"{old} was taken on main and the offline series is full; nothing pushed")
                if not off and n in OFFLINE:
                    n = OFFLINE[-1] + 1
            else:
                n = max(nums or [0]) + 1
            newid = f"{pre}-{n:03d}"
            used.add(newid)
            for part in (queued, run):
                for f in LOGS:
                    part[f] = part[f].replace(f'"{old}"', f'"{newid}"')
            RUN_MSG[0] = RUN_MSG[0].replace(old, newid)
            msg = f"opslog: id {old} was taken on main meanwhile; RENUMBERED to {newid} (use {newid}, not {old})"
            sys.stderr.write(msg + "\n")
            print(msg)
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


# C6: credential problems (no keychain, no prompt possible, bad or missing token) as git reports them
AUTH_FAIL = re.compile(r"could not read (Username|Password)|terminal prompts disabled|Device not configured|"
                       r"Authentication failed|Invalid username or token|Bad credentials|"
                       r"returned error: 40[13]|Permission to .* denied|HTTP Basic: Access denied|Permission denied \(publickey\)", re.I)
PLIST = os.environ.get("OPSLOG_GH_APP_PLIST") or os.path.expanduser("~/Library/LaunchAgents/com.sheijden.gh-app-refresh.plist")
_APP_TOKEN = []


def _app_conf():
    conf = {}
    for k in ("GH_APP_ID", "GH_APP_INSTALLATION_ID", "GH_APP_PRIVATE_KEY_FILE"):
        v = os.environ.get(k)
        if not v and os.path.exists("/usr/libexec/PlistBuddy") and os.path.exists(PLIST):
            q = subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Print :EnvironmentVariables:{k}", PLIST],
                               capture_output=True, text=True, timeout=20)
            v = q.stdout.strip() if q.returncode == 0 else ""
        conf[k] = v or ""
    return conf


def _mint_app_token():
    """A short-lived GitHub App installation token, minted in memory (never printed, never in argv of git). None if no route."""
    if _APP_TOKEN:
        return _APP_TOKEN[0]
    cmd = os.environ.get("OPSLOG_APP_TOKEN_CMD")
    if cmd:
        argv = shlex.split(cmd)
    else:
        c = _app_conf()
        tool = shutil.which("gh-token")
        if not tool or not all(c.values()):
            return None
        argv = [tool, "generate", "--app-id", c["GH_APP_ID"], "--installation-id", c["GH_APP_INSTALLATION_ID"],
                "--key", c["GH_APP_PRIVATE_KEY_FILE"], "--token-only"]
    for attempt in range(3):   # launchd starts can precede DNS/network by a few seconds
        try:
            q = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            q = None
        tok = q.stdout.strip() if q is not None and q.returncode == 0 else ""
        if tok and "\n" not in tok:
            _APP_TOKEN.append(tok)
            return tok
        time.sleep(2 * (attempt + 1))
    return None


def _scrub(text):
    for t in _APP_TOKEN:
        text = text.replace(t, "<hidden>")
    return re.sub(r"(?i)(authorization: basic )[A-Za-z0-9+=/]+", r"\1<hidden>", text)


def _app_env():
    tok = _mint_app_token()
    if not tok:
        return None
    ah = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
    _APP_TOKEN.append(ah)   # so _scrub also hides the encoded form
    return {"GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
            "GIT_CONFIG_KEY_1": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {ah}"}


def push_once():
    """One push of HEAD to main. (process, no_credential): keychain route first, then the GitHub App route (C6)."""
    p = git("push", "-q", "origin", "HEAD:refs/heads/main", check=False)
    if p.returncode == 0 or not AUTH_FAIL.search(p.stderr):
        return p, False
    env = _app_env()
    if env is None:
        return p, True
    p = git("push", "-q", "origin", "HEAD:refs/heads/main", check=False, extra_env=env)
    return p, p.returncode != 0 and bool(AUTH_FAIL.search(p.stderr))


def push(run, committed):
    """Push HEAD to main. True = pushed; False = queued (offline / remote unreachable). Stops on refusal (C3).
    committed: this run made the top commit (C3 drops exactly that one; queued commits are never dropped)."""
    for attempt in range(1, 6):
        p, no_cred = push_once()
        if p.returncode == 0:
            print(f"opslog: pushed {git('rev-parse', '--short', 'HEAD').stdout.strip()} to main")
            return True
        if p.returncode == TIMED_OUT:   # the push may still have landed; the next run's rebuild sees that
            print("opslog: QUEUED (push got no answer in time); pushed on the next online run")
            return False
        if no_cred:
            print("opslog: QUEUED (no usable push credential: keychain and GitHub App route both failed); "
                  "pushed on the next run with one")
            return False
        remote = git("ls-remote", "origin", "refs/heads/main", check=False)
        if remote.returncode != 0:
            print("opslog: QUEUED (remote unreachable); pushed on the next online run")
            return False
        remote_sha = remote.stdout.split()[0] if remote.stdout.split() else ""
        if remote_sha == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
            # not behind: the hook or the server refused. C3: drop this run's commit, stop.
            sys.stderr.write(_scrub(p.stderr)[-800:])
            if committed:
                git("reset", "-q", "--hard", "HEAD~1")
            stop(4, "push refused (hook/server, not behind); this run's commit is dropped, the line is NOT recorded")
        sys.stderr.write(f"opslog: main moved (try {attempt}); rebuilding on origin/main\n")
        if not fetch():
            print("opslog: QUEUED (fetch failed); pushed on the next online run")
            return False
        rebuild(run if committed else None)
        if git("rev-parse", "HEAD").stdout.strip() == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
            print("opslog: own lines were already on main (an earlier push landed)")
            return True
        committed = committed and any(run.values())     # no commit of this run left: C3 has nothing to drop
    stop(4, f"push failed 5 times; commit {git('rev-parse', '--short', 'HEAD').stdout.strip()} stays queued in {DATA}")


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
#   An empty spool still pushes log commits that wait in the checkout (made offline); without those: no network.
#   OPSLOG_NOPUSH=1: commit only, pending files stay, nothing is pushed (not the queue either); exit 0.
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


def flush():
    """Push queued commits. True = nothing left in the queue, False = still queued."""
    if not fetch():
        print("opslog: flush: remote unreachable; nothing pushed")
        return False
    rebuild()
    if git("rev-parse", "HEAD").stdout.strip() == git("rev-parse", "refs/remotes/origin/main").stdout.strip():
        print("opslog: flush: nothing queued")
        return True
    return push(None, committed=False)


def _push_queue():
    """Empty spool: push log commits made offline. Without any, or with OPSLOG_NOPUSH, stay silent and off the
    network."""
    if os.environ.get("OPSLOG_NOPUSH") == "1":
        return 0
    if not os.path.exists(os.path.join(WT, ".git")) and not os.path.exists(os.path.join(DATA, ".git")):
        return 0                                   # no checkout at all: nothing can be queued
    check_setup()
    q = git("rev-list", "-n", "1", "refs/remotes/origin/main..HEAD", "--", *LOGS, check=False)
    if q.returncode or not q.stdout.strip():       # no origin/main yet (never fetched) or nothing ahead of it
        return 0
    if git("status", "--porcelain", "--", *LOGS).stdout.strip():
        stop(2, f"uncommitted ops log lines in {DATA}; queue kept")
    return 0 if flush() else 4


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
        return 0 if dry else _push_queue()
    check_setup()
    if git("status", "--porcelain", "--", *LOGS).stdout.strip():
        stop(2, f"uncommitted ops log lines in {DATA}; spool kept")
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
    if os.environ.get("OPSLOG_NOPUSH") == "1":     # commit only; the next drain dedupes against the commit
        print(f"opslog: drain-spool QUEUED, not pushed (OPSLOG_NOPUSH); {len(pending)} line(s) kept in the spool")
        return 0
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


def _in_checkout(target):
    """The git checkout that holds target, or None. A copy never goes into one: skip-worktree or an ignore rule hides
    it from git status, but `git merge --ff-only` still stops on it as soon as main changes or removes the file, and
    the checkout then gets no code updates. Looks for .git on the real path, so a broken worktree link counts too."""
    d = os.path.realpath(target)
    while not os.path.lexists(os.path.join(d, ".git")):
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)
    return d


def _clean_temp(target):
    """Temp files of a run that was killed in _place(). Only old ones: another run may be writing now."""
    for n in os.listdir(target):
        path = os.path.join(target, n)
        if n.startswith(TMP_PREFIX) and time.time() - os.lstat(path).st_mtime > 3600:
            os.unlink(path)


def _place(target, name, data):
    """Atomic, and only when the content differs. Mode 0444: a tool that still appends to the copy fails loudly
    instead of losing its line at the next refresh. A symlink is replaced, never followed."""
    path = os.path.join(target, name)
    if os.path.isfile(path) and not os.path.islink(path):
        with open(path, "rb") as fh:
            if fh.read() == data and not os.stat(path).st_mode & 0o222:
                return
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=target)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o444)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def read_copy(refresh=False):
    """Put HEAD's logs and cmdb (origin/main plus queued lines) in every OPS_READ_COPY directory. False = a copy is
    not fresh; said on stderr, and the previous copy stays. Never stops the run: the log line itself is safe."""
    if not READ_COPY:
        return True
    ok = True

    def bad(msg):
        nonlocal ok
        ok = False
        sys.stderr.write(f"opslog: READ COPY NOT REFRESHED: {msg}\n")
    if DATA == WT:
        bad("OPS_READ_COPY needs a separate data checkout (OPS_DATA_DIR)")
        return ok
    try:
        if refresh:
            if git("status", "--porcelain", "--", *LOGS).stdout.strip():
                bad(f"uncommitted ops log lines in {DATA}; copying the last commit")
            elif fetch():
                rebuild()
            else:
                bad("data remote unreachable; copying what is here")
    except SystemExit:                             # stop() already said why
        ok = False
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        bad(f"refresh of the data checkout: {type(e).__name__}; copying what is here")
    content = {}
    for f in COPIED:
        try:
            p = subprocess.run(["git", "-C", DATA, "show", f"HEAD:{f}"], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            bad(f"{f}: {type(e).__name__}")
            continue
        if p.returncode:
            bad(f"{f} is not in the data checkout")
        else:
            content[os.path.basename(f)] = p.stdout
    for d in READ_COPY:
        if not os.path.isabs(d) or os.path.basename(d.rstrip("/")) != "ops" or not os.path.isdir(d):
            bad(f"{d} is not an existing absolute ops/ directory")
            continue
        repo = _in_checkout(d)
        if repo:
            bad(f"{d} lies in the git checkout {repo}; use a directory outside git")
            continue
        try:
            _clean_temp(d)
        except OSError as e:
            bad(f"{d}: old temp files not removed ({type(e).__name__})")
        for name, data in content.items():
            try:
                _place(d, name, data)
            except OSError as e:
                bad(f"{d}/{name}: {type(e).__name__}")
    if ok and refresh:
        for d in READ_COPY:
            try:
                with open(os.path.join(d, STAMP), "w") as fh:
                    fh.write(_utc() + "\n")
            except OSError as e:
                bad(f"{d}/{STAMP}: {type(e).__name__}")
    return ok


def main():
    args = sys.argv[1:]
    drain = args[:1] == ["drain-spool"]
    try:
        rc = run_command(args)
    except SystemExit as e:
        rc = e.code
    if drain and "--dry-run" in args:
        return rc
    if not read_copy(refresh=drain) and drain and not rc:
        return 8                                   # a drain may be repeated; other commands keep their own code
    return rc


def run_command(args):
    if args[:1] == ["drain-spool"]:
        return drain_spool(args[1:])
    if args[:1] == ["flush"]:                       # push queued commits now (C6); exit 0 pushed/nothing/queued
        check_setup()
        flush()
        return 0
    check_setup()
    if git("status", "--porcelain", "--", *LOGS).stdout.strip():
        stop(2, f"uncommitted ops log lines in {DATA}; commit or restore them first")
    online = fetch()
    if online:
        rebuild()
    elif args[:2] == ["incident", "new"]:
        stop(2, "offline: a new incident id is only allocated after a fetch of origin/main")
    pre = {f: read(f) for f in LOGS}
    env = dict(os.environ)
    env.pop("OPS_ID_OFFLINE", None)
    if online:
        env.update(_ssh_env(env))      # ops/ops fetches once more to allocate an id
    else:
        env["OPS_ID_OFFLINE"] = "1"    # `change new`: number from the offline series; events allocate no id
    rc = subprocess.run([sys.executable, os.path.join(WT, "ops", "ops"), *args], env=env).returncode
    if rc:
        sys.exit(rc)
    post = {f: read(f) for f in LOGS}
    if post == pre:
        if online and os.environ.get("OPSLOG_NOPUSH") != "1" and git("rev-parse", "HEAD").stdout.strip() != git("rev-parse", "refs/remotes/origin/main").stdout.strip():
            push(None, committed=False)             # read-only command, but queued commits wait: drain them (C6)
        return 0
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
