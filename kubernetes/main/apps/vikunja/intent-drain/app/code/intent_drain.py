#!/usr/bin/env python3
"""Intent queue drain: custodian of mypka/vikunja-intents (wq-212 design, wq-362 build).

The cluster never writes the vault. This drain only validates, acknowledges, dead-letters and
measures the forge queue; the applier (MacBook) stays the one that applies intents to the vault.

One run, given a clone of the queue (--intents) and a depth-1 clone of the vault projection
(--vault, ledger NAMES only):
  * ack        id is a ledger name               -> git mv to acked/YYYY/MM/
  * duplicate  id already in acked/index, same sha -> removed from the top level
  * conflict   id already in acked/index, other sha -> dead-letter (cause "conflict"), never acked
  * dead-letter anything invalid (closed cause list, DEAD_CAUSES) -> dead-letter/YYYY/MM/ + .reason
  * pending    everything else stays and is counted
  * purge      acked/ FILES older than ACKED_KEEP_DAYS; their index lines stay forever (Argus C2)

State lives in the queue repo itself: acked/index, one line per acked id,
  "<intent_id> <sha256 of the .md bytes> <sha256 of the audio bytes or -> <acked_at UTC>"
append-only, never purged (Argus C2). No PVC (Argus C5). It adds no exposure: the bytes it hashes
are already in the same repo.

Invariant (before any commit): every top-level path that disappears is either moved byte-identical
to acked/ (and its stem is a ledger name) or to dead-letter/, or is a duplicate whose bytes match its
index line; no top-level file is modified; nothing outside the top level is removed except purged
acked/ files that have an index line; acked/index only grows by appending. Failure: exit 3, no push.

Output: per-item events for dead letters and conflicts only (intent id or, for a bad name, a hash of
the name; never content), then ONE summary line with counts only (Argus C4: no intent id in it).

Safety: DRY_RUN=1 does every move in the throwaway clone and runs the invariant on the staged tree,
then stops (no commit, no push). Anything but DRY_RUN=1 is refused (exit 78) unless ACK_ENABLED=1;
that switch is held back until Argus C1 and C3 are met.

Exit: 0 ok, 3 invariant, 4 push failed, 5 DNS guard (egress policy not as expected), 78 config.
Stdlib only; runs on the vendor image python:3.13.15-bookworm.
"""
import argparse
import hashlib
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# The intent contract (verbs, id/task/ref regexes, size limits) comes from vault_core.py in the
# vikunja-sync ConfigMap, so the drain and the sync never disagree on what a valid intent is.
_shared = os.environ.get("INTENT_SHARED_CODE", "/srv/shared")
if _shared not in sys.path:
    sys.path.insert(0, _shared)
from vault_core import (AUDIO_EXT, DATE_OR_NULL_RE, INTENT_ID_RE, MAX_AUDIO, MAX_TEXT,  # noqa: E402
                        REF_RE, SLUG_OR_NULL_RE, SOURCE_RE, TASK_ID_RE, VERBS)

SERVICE = "intent-drain"
LEDGER_RE = re.compile(r"^Team Knowledge/intents/(applied|rejected)/[0-9]{4}/[0-9]{2}/"
                       r"(int-[0-9]{8}-[0-9]{6}-[0-9a-f]{6})\.md$")
AUDIO_EXTS = frozenset(AUDIO_EXT.values())
SURFACES = ("app", "vikunja", "mini")            # anything else counts as "other"
DEAD_CAUSES = ("name", "frontmatter", "too-large", "symlink", "orphan-audio", "audio-missing", "conflict")
INDEX = "acked/index"
TRUNC = " […afgekapt]"
TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
REQUIRED = ("intent_id", "ts", "actor", "surface", "verb", "task", "ref", "idempotency_key", "audio")
# Top-level files that belong to the repo, not to the queue.
REPO_FILES = frozenset({"README.md", ".gitattributes", ".gitignore", ".gitkeep"})
ACKED_KEEP_DAYS = 14

EXIT_OK, EXIT_INVARIANT, EXIT_PUSH, EXIT_DNS, EXIT_CONFIG = 0, 3, 4, 5, 78


class InvariantError(Exception):
    pass


def emit(obj, stream=None):
    obj = {"service": SERVICE, **obj}
    print(json.dumps(obj, sort_keys=True, separators=(",", ":")), file=stream or sys.stdout, flush=True)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args, check=True, inp=None):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, input=inp, check=False)
    if check and r.returncode != 0:
        # git's stderr can echo paths (= intent ids); keep it out of the log, report the verb only.
        raise RuntimeError(f"git {args[0]} failed rc={r.returncode}")
    return r.stdout.decode("utf-8", "replace")


# ── Ledger and index ──────────────────────────────────────────────────────────────────────────
def ledger_ids(vault):
    out = git(vault, "ls-files", "-z", "--", "Team Knowledge/intents")
    ids = set()
    for path in out.split("\0"):
        m = LEDGER_RE.match(path)
        if m:
            ids.add(m.group(2))
    return ids


def parse_index(text):
    """Returns {id: (md_sha, audio_sha, acked_at)}. A malformed line is an invariant breach: the
    index is the only memory of what was acked, so it is never silently skipped."""
    idx = {}
    for n, line in enumerate(text.splitlines(), 1):
        parts = line.split(" ")
        if (len(parts) != 4 or not INTENT_ID_RE.fullmatch(parts[0])
                or not re.fullmatch(r"[0-9a-f]{64}", parts[1])
                or not (parts[2] == "-" or re.fullmatch(r"[0-9a-f]{64}", parts[2]))
                or not TS_RE.fullmatch(parts[3])):
            raise InvariantError(f"acked/index line {n} malformed")
        if parts[0] in idx and idx[parts[0]][:2] != tuple(parts[1:3]):
            raise InvariantError(f"acked/index line {n} contradicts an earlier line")
        idx.setdefault(parts[0], (parts[1], parts[2], parts[3]))
    return idx


# ── Validation ────────────────────────────────────────────────────────────────────────────────
def parse_frontmatter(raw):
    """(dict, body) or None. Plain `key: value` lines between two --- lines, as write_intent writes."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        return None
    try:
        end = lines.index("---", 1)
    except ValueError:
        return None
    fm = {}
    for line in lines[1:end]:
        key, sep, val = line.partition(": ")
        if not sep or not re.fullmatch(r"[a-z_]+", key) or key in fm:
            return None
        fm[key] = val
    return fm, "\n".join(lines[end + 1:])


def own_audio_name(stem, audio):
    if audio in (None, "", "null"):
        return None
    base, dot, ext = audio.rpartition(".")
    return audio if dot and base == stem and ext in AUDIO_EXTS else False


def validate(stem, raw):
    """Returns (cause or None, fm). Mirrors write_intent's rules for what a stored intent looks like."""
    if len(raw) > 64 * 1024:
        return "too-large", None
    parsed = parse_frontmatter(raw)
    if parsed is None:
        return "frontmatter", None
    fm, body = parsed
    if any(k not in fm for k in REQUIRED):
        return "frontmatter", fm
    if fm["intent_id"] != stem or not TS_RE.fullmatch(fm["ts"]) or fm["verb"] not in VERBS:
        return "frontmatter", fm
    if fm["task"] != "null" and not TASK_ID_RE.fullmatch(fm["task"]):
        return "frontmatter", fm
    if fm["ref"] != "null" and not REF_RE.fullmatch(fm["ref"]):
        return "frontmatter", fm
    if fm.get("source", "null") != "null" and not SOURCE_RE.fullmatch(fm["source"]):
        return "frontmatter", fm
    if fm["verb"] == "due" and not (DATE_OR_NULL_RE.fullmatch(fm.get("value", "")) and
                                    DATE_OR_NULL_RE.fullmatch(fm.get("expect", ""))):
        return "frontmatter", fm
    if fm["verb"] == "assign" and not (SLUG_OR_NULL_RE.fullmatch(fm.get("value", "")) and
                                       SLUG_OR_NULL_RE.fullmatch(fm.get("expect", ""))):
        return "frontmatter", fm
    if own_audio_name(stem, fm["audio"]) is False:
        return "frontmatter", fm
    if (fm["verb"] == "voice") != bool(own_audio_name(stem, fm["audio"])):
        return "frontmatter", fm
    if len(body.strip()) > MAX_TEXT + len(TRUNC):
        return "too-large", fm
    return None, fm


def ts_epoch(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def month_dir(stem):
    return f"{stem[4:8]}/{stem[8:10]}"


def name_ref(name):
    """How a per-item event names a file: the id if it is one, else a hash (a bad name can be anything)."""
    stem = name.rsplit(".", 1)[0]
    return {"intent_id": stem} if INTENT_ID_RE.fullmatch(stem) else {"name_sha": sha256(name.encode())[:16]}


# ── One run ───────────────────────────────────────────────────────────────────────────────────
def plan_and_stage(repo, ledger, now, max_ack=None):
    """Does every move in the work tree and the git index (never commits). Returns counters."""
    repo = Path(repo)
    c = {"queue_files": 0, "pending": 0, "pending_by_verb": {}, "pending_by_surface": {},
         "oldest_pending_s": 0, "acked": 0, "ack_deferred": 0, "duplicates": 0, "conflicts": 0,
         "dead_lettered": 0, "dead_lettered_by_cause": {}, "ack_lag_s_max": 0, "purged": 0,
         "unexpected_dirs": 0, "ledger_names": len(ledger)}
    idx_path = repo / INDEX
    index_text = idx_path.read_text(encoding="utf-8") if idx_path.exists() else ""
    index = parse_index(index_text)
    c["index_entries"] = len(index)
    new_lines = []
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    top = sorted(p for p in repo.iterdir() if p.name != ".git")
    names = {p.name for p in top}

    def dead(name, cause, extra=()):
        c["dead_lettered"] += 1
        c["dead_lettered_by_cause"][cause] = c["dead_lettered_by_cause"].get(cause, 0) + 1
        emit({"event": "dead_letter", "cause": cause, **name_ref(name)}, sys.stderr)
        stem = name.rsplit(".", 1)[0]
        sub = month_dir(stem) if INTENT_ID_RE.fullmatch(stem) else "unsorted"
        dst = repo / "dead-letter" / sub
        dst.mkdir(parents=True, exist_ok=True)
        for n in (name, *extra):
            git(repo, "mv", "--", n, f"dead-letter/{sub}/{n}")
        reason = dst / f"{name}.reason"
        reason.write_text(cause + "\n", encoding="utf-8")
        git(repo, "add", "--", str(reason.relative_to(repo)))

    handled = set()
    for p in top:
        name = p.name
        if name in REPO_FILES or name in ("acked", "dead-letter") or name in handled:
            continue
        c["queue_files"] += 1
        stem, dot, ext = name.rpartition(".")
        if p.is_symlink():
            dead(name, "symlink")
            continue
        if not p.is_file():
            c["unexpected_dirs"] += 1                       # left alone, only counted
            continue
        if not INTENT_ID_RE.fullmatch(stem):
            dead(name, "name")
            continue
        if ext != "md":
            if ext in AUDIO_EXTS and f"{stem}.md" in names:
                continue                                   # handled with its .md below
            dead(name, "orphan-audio" if ext in AUDIO_EXTS else "name")
            continue
        raw = p.read_bytes()
        cause, fm = validate(stem, raw)
        audio_name = own_audio_name(stem, fm.get("audio")) if fm else None
        audio_path = repo / audio_name if audio_name else None
        if cause is None and audio_name:
            if audio_path.is_symlink():
                cause = "symlink"
            elif not audio_path.is_file():
                cause = "audio-missing"
            elif audio_path.stat().st_size > MAX_AUDIO:
                cause = "too-large"
        extra = (audio_name,) if audio_name and (audio_path.is_symlink() or audio_path.exists()) else ()
        handled.update(extra)
        if cause:
            dead(name, cause, extra)
            continue
        md_sha = sha256(raw)
        a_sha = sha256(audio_path.read_bytes()) if audio_name else "-"
        if stem in index:
            if index[stem][:2] == (md_sha, a_sha):
                c["duplicates"] += 1
                git(repo, "rm", "-q", "--", name, *extra)
            else:
                c["conflicts"] += 1                        # also a dead letter, cause "conflict"
                dead(name, "conflict", extra)
            continue
        if stem in ledger:
            if max_ack is not None and c["acked"] >= max_ack:
                c["ack_deferred"] += 1
                continue
            sub = f"acked/{month_dir(stem)}"
            (repo / sub).mkdir(parents=True, exist_ok=True)
            for n in (name, *extra):
                git(repo, "mv", "--", n, f"{sub}/{n}")
            new_lines.append(f"{stem} {md_sha} {a_sha} {now_s}")
            index[stem] = (md_sha, a_sha, now_s)
            c["acked"] += 1
            c["ack_lag_s_max"] = max(c["ack_lag_s_max"], int(now.timestamp() - ts_epoch(fm["ts"])))
            continue
        c["pending"] += 1
        verb = fm["verb"]
        surf = fm["surface"] if fm["surface"] in SURFACES else "other"
        c["pending_by_verb"][verb] = c["pending_by_verb"].get(verb, 0) + 1
        c["pending_by_surface"][surf] = c["pending_by_surface"].get(surf, 0) + 1
        c["oldest_pending_s"] = max(c["oldest_pending_s"], int(now.timestamp() - ts_epoch(fm["ts"])))

    # Purge acked/ FILES past the keep window; the index line stays (Argus C2).
    acked_root = repo / "acked"
    if acked_root.is_dir():
        for f in sorted(acked_root.glob("*/*/*")):
            stem = f.name.rsplit(".", 1)[0]
            if stem in index and now.timestamp() - ts_epoch(index[stem][2]) > ACKED_KEEP_DAYS * 86400:
                git(repo, "rm", "-q", "--", str(f.relative_to(repo)))
                c["purged"] += 1

    if new_lines:
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not index_text or index_text.endswith("\n") else "\n"
        idx_path.write_text(index_text + sep + "\n".join(new_lines) + "\n", encoding="utf-8")
        git(repo, "add", "--", INDEX)
    return c


def check_invariant(repo, ledger, base="HEAD"):
    """Independent of plan_and_stage: reads only git's view of base vs the staged tree."""
    repo = Path(repo)
    base_tree = git(repo, "rev-parse", f"{base}^{{tree}}").strip() if base_exists(repo, base) else None
    new_tree = git(repo, "write-tree").strip()
    if base_tree is None:
        return
    rows = git(repo, "diff-tree", "-r", "--no-renames", "-z", base_tree, new_tree).split("\0")
    deleted, added, modified = {}, {}, []
    i = 0
    while i + 1 < len(rows):
        meta, path = rows[i], rows[i + 1]
        i += 2
        f = meta.split(" ")
        status, old_oid, new_oid = f[4], f[2], f[3]
        if status == "D":
            deleted[path] = old_oid
        elif status == "A":
            added[path] = new_oid
        else:
            modified.append(path)

    def blob(tree, path):
        return subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{tree}:{path}"],
                              capture_output=True, check=True).stdout

    old_index_raw = blob(base_tree, INDEX).decode() if _in_tree(repo, base_tree, INDEX) else ""
    new_index_raw = blob(new_tree, INDEX).decode() if _in_tree(repo, new_tree, INDEX) else ""
    old_index, new_index = parse_index(old_index_raw), parse_index(new_index_raw)
    if not new_index_raw.startswith(old_index_raw):
        raise InvariantError("acked/index was rewritten, not appended")

    def indexed_sha(index, path):
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if stem not in index:
            return None
        return index[stem][0] if path.endswith(".md") else index[stem][1]
    for path in modified:
        if path != INDEX:
            raise InvariantError("a file was modified in place")
    added_oids = {}
    for path, oid in added.items():
        added_oids.setdefault(oid, []).append(path)
    for path, oid in deleted.items():
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if "/" not in path:                                   # top level: a queue file left
            dests = added_oids.get(oid, [])
            if any(d.startswith("dead-letter/") for d in dests):
                continue
            if any(d.startswith("acked/") for d in dests):
                if stem not in ledger:
                    raise InvariantError("a file was acked without a ledger name")
                if indexed_sha(new_index, path) != sha256(blob(base_tree, path)):
                    raise InvariantError("an acked file does not match its index line")
                continue
            if indexed_sha(old_index, path) == sha256(blob(base_tree, path)):
                continue                                      # byte-identical duplicate of an indexed ack
            raise InvariantError("a pending, unledgered file would be lost")
        if path.startswith("acked/") and stem in new_index:
            continue                                          # purge: the index line stays
        raise InvariantError("a file outside the queue top level was removed")
    for path in added:
        if "/" not in path:
            raise InvariantError("a file was added to the queue top level")
        if path.startswith("acked/") and path != INDEX:
            stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if stem not in new_index:
                raise InvariantError("an acked file has no index line")
    if set(old_index) - set(new_index):
        raise InvariantError("acked/index lost a line")


def base_exists(repo, ref):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", f"{ref}^{{commit}}"],
                          capture_output=True).returncode == 0


def _in_tree(repo, tree, path):
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{tree}:{path}"],
                          capture_output=True).returncode == 0


# ── DNS guard (Argus C5) ──────────────────────────────────────────────────────────────────────
def dns_rcode(name, server, timeout=3.0, port=53):
    """Sends one A query straight to the pod's resolver; returns the RCODE (5 = REFUSED) or None."""
    qid = random.randint(0, 0xFFFF)
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    for label in name.rstrip(".").split("."):
        q += bytes([len(label)]) + label.encode("ascii")
    q += b"\x00" + struct.pack(">HH", 1, 1)
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            s.sendto(q, (server, port))
            data, _ = s.recvfrom(4096)
        except OSError:
            return None
    if len(data) < 12 or struct.unpack(">H", data[:2])[0] != qid:
        return None
    return struct.unpack(">H", data[2:4])[0] & 0x000F


def dns_guard(allowed, denied, resolv="/etc/resolv.conf", port=53):
    """The allowed name must answer NOERROR, every other name REFUSED (the CNP's DNS rule)."""
    try:
        server = next(line.split()[1] for line in Path(resolv).read_text().splitlines()
                      if line.startswith("nameserver "))
    except (OSError, StopIteration, IndexError):
        return {"dns_guard": "no-resolver"}, False
    res = {"allowed_ok": dns_rcode(allowed, server, port=port) == 0}
    res["denied_refused"] = sum(1 for n in denied if dns_rcode(n, server, port=port) == 5)
    res["denied_total"] = len(denied)
    ok = res["allowed_ok"] and res["denied_refused"] == len(denied)
    return {"dns_guard": "ok" if ok else "fail", **res}, ok


# ── Main ──────────────────────────────────────────────────────────────────────────────────────
def mode_from_env(env):
    """(dry_run, error). Hard guard: anything but DRY_RUN=1 needs ACK_ENABLED=1 as well."""
    dry = env.get("DRY_RUN", "1")
    if dry == "1":
        return True, None
    if env.get("ACK_ENABLED") != "1":
        return True, "live acks refused: DRY_RUN is not 1 and ACK_ENABLED is not set"
    return False, None


def push(repo, ledger, rounds=3):
    for _ in range(rounds):
        if subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "HEAD:main"],
                          capture_output=True).returncode == 0:
            return True
        git(repo, "pull", "-q", "--rebase", "origin", "main")
        check_invariant(repo, ledger, base="origin/main")
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--intents", required=True)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--dns-check", action="store_true")
    a = ap.parse_args(argv)
    summary = {"event": "summary"}

    def done(code, **kw):
        summary.update(kw, exit=code)
        emit(summary)
        return code

    dry, err = mode_from_env(os.environ)
    summary["dry_run"] = dry
    if err:
        emit({"event": "config_error", "detail": err}, sys.stderr)
        return done(EXIT_CONFIG)
    max_ack = os.environ.get("MAX_ACK", "")
    if max_ack and not max_ack.isdigit():
        return done(EXIT_CONFIG)
    max_ack = int(max_ack) if max_ack else None

    if a.dns_check:
        res, ok = dns_guard(os.environ.get("DNS_ALLOWED", "forgejo-ssh.devtools.svc.cluster.local"),
                            [n for n in os.environ.get("DNS_DENIED", "").split(",") if n])
        summary.update(res)
        if not ok:
            return done(EXIT_DNS)

    now = datetime.now(timezone.utc)
    try:
        ledger = ledger_ids(a.vault)
        counts = plan_and_stage(a.intents, ledger, now, max_ack)
        summary.update(counts)
        check_invariant(a.intents, ledger)
    except InvariantError as e:
        emit({"event": "invariant_failed", "detail": str(e)}, sys.stderr)
        return done(EXIT_INVARIANT)
    except RuntimeError as e:
        emit({"event": "run_failed", "detail": str(e)}, sys.stderr)
        return done(1)
    summary["invariant"] = "ok"
    if dry:
        return done(EXIT_OK, pushed=False)
    if subprocess.run(["git", "-C", a.intents, "diff", "--cached", "--quiet"]).returncode == 0:
        return done(EXIT_OK, pushed=False)
    git(a.intents, "-c", "user.name=intent-drain", "-c", "user.email=intent-drain@cluster.local",
        "commit", "-q", "-m", f"intent-drain: acked {counts['acked']}, duplicates {counts['duplicates']}, "
        f"dead-lettered {counts['dead_lettered']}, purged {counts['purged']}")
    try:
        ok = push(a.intents, ledger)
    except InvariantError as e:
        emit({"event": "invariant_failed", "detail": str(e)}, sys.stderr)
        return done(EXIT_INVARIANT)
    except RuntimeError:
        ok = False
    return done(EXIT_OK if ok else EXIT_PUSH, pushed=ok)


if __name__ == "__main__":
    sys.exit(main())
