#!/usr/bin/env python3
"""Push one ref to one forge repo with that repo's own write deploy key (chg-2026-11-13-002 L3 + L4, wq-140).

HONEST RECORD (P2): this script is hygiene, not containment. Any uid-501 process (myPKA included) can read the key
file and push without this script. The load-bearing controls are forge-side: branch/tag protection (P1/T1), the
commit pin with reviewed pin moves (P3/L6), and the forge-side audit in the daily posture scan (L5).

Usage:
  forge-deploy-key-push.py <chg-id> <owner/repo> <git-dir> <ref>=<sha> --key ~/.ssh/forge-<repo>-push [--dry-run]

Steps (any failure refuses, fail closed; exactly one changes.jsonl line per invocation, written by the script, L4):
  1 registry   the repo has an ACTIVE entry in deploy-keys.json, and --key is that entry's key_file.
  2 key (L1)   regular file, not a symlink, owned by this uid, mode 0600 or tighter, SHA256 fingerprint equal to
               the registry, and NOT loaded in ssh-agent.
  3 ref        refs/heads/<branch> only, full 40-hex sha present locally; deletions refused; tags refused (Forgejo
               protected tags have no deploy-key allowlist, T5); the branch must match the entry's allow_branches
               AND the first matching live forge protection rule must allow deploy keys (rows from Prometheus, see 3b).
  4 fetch      the remote branches are fetched with the same key into refs/forge-push/<owner>/<repo>/*.
  5 ff         an existing branch must be an ancestor of <sha> (merge-base --is-ancestor); never a force push.
  3b inventory K1 a+b (Argus wq-140 delta): per registry repo the write deploy keys are exactly the registered one,
               and each registered key is on one repo only; any mismatch refuses. Rows come from the CNPG exporter
               metrics cnpg_forgejo_* (no exec, no SQL; tsk-2026-09-15-014). A missing, incomplete (series count
               differs from the row count), duplicated or older than 180 s measurement refuses. The rows can lag
               the forge by about one scrape interval.
  6 scans      over the commits new to the forge: client terms 0 (AGR-073, boolean only, fail closed; the v2 keyed term
               file ~/.config/pka-chase/v2/client-terms.sha256 via client_filter.load_terms, as the handoff prescan;
               PKA_CHASE_TERMS_SCAN or --client-terms override) and gitleaks clean (default rules; gitleaks:allow,
               .gitleaksignore and .gitleaks.toml do not count, and diffs are read with --text so no attribute hides
               content: tsk-2026-12-22-142). gitleaks' default rules also skip whole paths (lock files, vendored folders,
               images, documents), so the added lines are read once more without any path; only go.sum and npm
               checksums are cut out there (tsk-2026-12-22-149). Both also read content without its NUL bytes; the term
               filter reads UTF-16 and UTF-32 text decoded as well. Of binary content it gets only the readable
               stretches (12 characters or more, or 4 to 11 between NUL bytes), plus git's own text diff (without
               --text). Packed content (zip and Office, pdf, gzip, lz4, lzma and the like, recognised by content) is
               refused with its path and kind; ordinary binary files such as images pass.
  7 probe      control-repo write probe: `git push --dry-run` with the key to the control repo (holds none of our
               keys) MUST be refused by Forgejo with "Public (Deploy) Key: <id>" equal to the registered id.
               Accepted = the key writes outside its repo = L7 revoke trigger.
  8 push       plain `git push <sha>:refs/heads/<branch>` (no +, no tags). --dry-run stops at `git push --dry-run`.
  9 readback   ls-remote (forge-read alias, else the push key) must show <sha>: MATCH. For the push-key repos
               (print3d, secure-access-mobile-app) this is the same credential as the push.
SSH: ssh -F none, -i <key>, IdentitiesOnly, IdentityAgent none, pinned known_hosts (this directory), StrictHostKeyChecking.
Nothing secret is printed: the key path, the public fingerprint and forge ids are public; a client hit is a boolean.
Exit 0 = pushed (or dry run passed) and read back, 1 = refused or failed.
"""
from __future__ import annotations

import argparse
import codecs
import datetime as dt
import importlib.util
import json
import math
import os
import pathlib
import pwd
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
REGISTRY = HERE / "deploy-keys.json"
KNOWN_HOSTS = HERE / "known_hosts"
OPS_CLI = ROOT / "ops" / "ops"
# tsk-2026-12-20-114: the L4 line goes through the opslog worktree (fetch, id on origin/main, gitleaks, push), never
# into the clone this script happens to run from (a worktree under ~/.team-work lost 21 lines that way).
OPSLOG_SH = pathlib.Path(os.environ.get("OPSLOG_WT") or pathlib.Path.home() / "Code/homelab-migration/vdhinfra-opslog") \
    / "hack" / "ops" / "opslog.sh"
CHG_RE = re.compile(r"^chg-\d{4}-\d{2}-\d{2}-\d{3}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
PROBE_RE = re.compile(r"Forgejo: Public \(Deploy\) Key: (\d+):.* is not authorized to")
ZERO = "0" * 40
# The allowed read route to Prometheus on the Mini; from the password database, not from $HOME.
PROM_CMD = (str(pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / "pka-larry-session/bin/pka-gate-kube"),
            "prom", "query")
MAX_METRIC_AGE = 180        # seconds; an older sample refuses
METRIC_DK = "cnpg_forgejo_deploy_key_mode"
METRIC_PB = "cnpg_forgejo_protected_branch_"
RULE_COLS = {"can_push": "can_push", "enable_whitelist": "enable_whitelist",
             "deploy_keys": "whitelist_deploy_keys", "created_unix": "created"}
COUNT_DK = "cnpg_forgejo_inventory_deploy_keys"
COUNT_PB = "cnpg_forgejo_inventory_protected_branches"
METRICS = (METRIC_DK, *(METRIC_PB + c for c in RULE_COLS), COUNT_DK, COUNT_PB)
DEFAULT_CLIENT_TERMS = "~/.config/pka-chase/v2/client-terms.sha256"   # F1: same file as the handoff prescan
INVENTORY = ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts/forge_inventory.py"
GLOB_REFUSE = "[]\\!{}"   # F2: gobwas classes, escapes, negation and braces: refuse instead of guessing


class Refused(Exception):
    """A check said no. The message is safe to print and goes into the change-log line."""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def glob_re(pattern: str) -> re.Pattern:
    """Forgejo protected-branch glob (gobwas/glob, separator '/'): ** any, * and ? within one path segment.
    F2: a pattern with [ ] \\ ! { } uses gobwas syntax this parser does not model: Refused (fail closed)."""
    bad = sorted({c for c in pattern if c in GLOB_REFUSE})
    if bad:
        raise Refused("glob %r uses %s, which this script does not parse; refusing instead of guessing"
                      % (pattern, " ".join(bad)))
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
            continue
        if c == "*":
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        else:
            out += re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def is_glob(name: str) -> bool:
    """gobwas syntax.Special, as Forgejo IsRuleNameSpecial: any of * ? [ ] { } \\ ! makes the name a glob."""
    return any(ch in name for ch in "*?[]{}\\!")


def first_rule(rules: list[dict], branch: str) -> dict | None:
    """Forgejo 15.0.9 order (models/git/protected_branch_list.go:27-35): plain names first (matched with EqualFold),
    then globs by CreatedUnix, oldest first. Ties are broken by id here (sort.Slice is not stable)."""
    for r in rules:
        if not is_glob(r["name"]) and r["name"].lower() == branch.lower():
            return r
    for r in sorted((r for r in rules if is_glob(r["name"])), key=lambda r: (r.get("created", 0), r.get("id", 0))):
        if glob_re(r["name"]).match(branch):
            return r
    return None


def rule_allows_deploy_key(rule: dict | None) -> bool:
    if rule is None:
        return True
    return bool(rule["can_push"]) and (not rule["enable_whitelist"] or bool(rule["whitelist_deploy_keys"]))


class Forge:
    """Everything that talks to the forge or the cluster. Tests replace it with local bare repos."""

    def __init__(self, registry: dict, key_path: str):
        self.reg = registry
        self.key = key_path
        self.prom_cmd = list(PROM_CMD)      # tests inject their own
        self._snapshot = None

    def url(self, repo: str) -> str:
        return "ssh://git@%s:%d/%s.git" % (self.reg["forge_ssh_host"], self.reg["forge_ssh_port"], repo)

    def env(self) -> dict:
        ssh = ["ssh", "-F", "none", "-i", self.key, "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
               "-o", "UserKnownHostsFile=%s" % KNOWN_HOSTS, "-o", "GlobalKnownHostsFile=/dev/null",
               "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=%s" % self.reg["forge_ssh_host"],
               "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "PasswordAuthentication=no",
               "-o", "KbdInteractiveAuthentication=no", "-o", "UpdateHostKeys=no"]
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSH")}
        env.update(GIT_SSH_COMMAND=" ".join(shlex.quote(a) for a in ssh), GIT_TERMINAL_PROMPT="0",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        return env

    # ── live forge rows from Prometheus (tsk-2026-09-15-014): no exec, no SQL ─────────────────────────────
    # The CNPG exporter on the forge-pg primary publishes the rows (forge-pg-oidc-links-queries). Every reading is
    # fail closed: a missing, incomplete, duplicated or stale measurement refuses the push.

    def query(self, promql: str) -> list:
        """One instant query through the injectable command (self.prom_cmd + [promql]); returns the vector."""
        try:
            r = subprocess.run([*self.prom_cmd, promql], capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise Refused("metrics query failed (exit %d); fail closed" % r.returncode)
            d = json.loads(r.stdout)
            if d["status"] != "success" or d["data"]["resultType"] != "vector":
                raise ValueError
            return list(d["data"]["result"])
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            raise Refused("metrics query gave no usable answer; fail closed") from None

    def snapshot(self) -> tuple[list[dict], list[dict]]:
        """(deploy_keys, protected branch rules), site-wide, complete and fresh; read once per push."""
        if self._snapshot is not None:
            return self._snapshot
        vec = {m: self.query(m) for m in METRICS}
        for metric in METRICS:          # after the values, so the age is never understated
            age = self._single(self.query("max(time() - timestamp(%s))" % metric), "age of " + metric)
            if not 0 <= age <= MAX_METRIC_AGE:
                raise Refused("stale measurement: %s is %.0f s old (limit %d)" % (metric, age, MAX_METRIC_AGE))
        n_dk = self._single(vec[COUNT_DK], COUNT_DK)
        n_pb = self._single(vec[COUNT_PB], COUNT_PB)
        if n_dk < 1 or n_pb < 1:
            raise Refused("empty measurement: the forge reports 0 deploy keys or 0 protection rules")
        keys = {}
        for series in vec[METRIC_DK]:
            m, v = self._row(series)
            try:
                kid = int(m["deploy_key_id"])
                row = {"deploy_key_id": kid, "public_key_id": int(m["public_key_id"]),
                       "repo_id": int(m["repo_id"]), "repo": m.get("repo", ""), "mode": v}
            except (KeyError, ValueError, TypeError):
                raise Refused("malformed %s series" % METRIC_DK) from None
            if kid in keys:
                raise Refused("duplicate deploy_key_id %d in the measurement" % kid)
            keys[kid] = row
        if len(keys) != n_dk:
            raise Refused("incomplete measurement: %d deploy key series, %d rows" % (len(keys), n_dk))
        rules: dict[int, dict] = {}
        for col, field in RULE_COLS.items():
            metric, seen = METRIC_PB + col, set()
            for series in vec[metric]:
                m, v = self._row(series)
                try:
                    rid = int(m["rule_id"])
                    ident = {"id": rid, "name": m["rule"], "repo": m.get("repo", "")}
                except (KeyError, ValueError, TypeError):
                    raise Refused("malformed %s series" % metric) from None
                if rid in seen:
                    raise Refused("duplicate rule_id %d in %s" % (rid, metric))
                seen.add(rid)
                rule = rules.setdefault(rid, dict(ident))
                if any(rule[k] != ident[k] for k in ident):
                    raise Refused("rule %d differs between metrics" % rid)
                if field != "created" and v not in (0, 1):
                    raise Refused("%s holds a value that is not 0 or 1" % metric)
                rule[field] = v if field == "created" else bool(v)
            if len(seen) != n_pb:
                raise Refused("incomplete measurement: %d %s series, %d rows" % (len(seen), metric, n_pb))
        if len(rules) != n_pb:
            raise Refused("incomplete measurement: protection rule series do not line up per rule")
        self._snapshot = (list(keys.values()), list(rules.values()))
        return self._snapshot

    @staticmethod
    def _row(series) -> tuple[dict, int]:
        try:
            m = series["metric"]
            if "***" in m.get("repo", ""):
                raise ValueError
            return m, int(float(series["value"][1]))
        except (KeyError, IndexError, TypeError, ValueError, OverflowError, AttributeError):
            raise Refused("malformed or masked series in the measurement") from None

    @staticmethod
    def _single(vector: list, what: str) -> float:
        try:
            if len(vector) != 1:
                raise ValueError
            v = float(vector[0]["value"][1])
            if not math.isfinite(v):
                raise ValueError
            return v
        except (KeyError, IndexError, TypeError, ValueError):
            raise Refused("missing measurement: %s" % what) from None

    def rules(self, repo: str) -> list[dict]:
        """Live protection rules of one repo, from the complete site-wide measurement."""
        return [r for r in self.snapshot()[1] if r["repo"].lower() == repo.lower()]

    def deploy_keys(self) -> list[dict]:
        """K1 a+b: every deploy_key row site-wide (ids, repo, mode; no key material)."""
        return self.snapshot()[0]

    def readback(self, repo: str, branch: str, method: str) -> str | None:
        if method == "forge-read":
            url, env = "ssh://forge-read/%s.git" % repo, dict(os.environ, GIT_TERMINAL_PROMPT="0")
        else:
            url, env = self.url(repo), self.env()
        out = subprocess.run(["git", "ls-remote", url, "refs/heads/" + branch], capture_output=True, text=True,
                             env=env, timeout=60).stdout.split()
        return out[0] if out else None


# tsk-2026-12-22-142: for every diff that is scanned. A `-diff` or textconv attribute would otherwise replace the
# content with "Binary files differ" or a converter's output, for the term filter and for gitleaks' own git log.
FULL_DIFF = ["--text", "--no-textconv", "--no-ext-diff"]


# Bytes that are not UTF-8 (FULL_DIFF shows binary files too) read as latin-1: no crash, accented letters survive.
codecs.register_error("latin1-fallback", lambda e: (e.object[e.start:e.end].decode("latin-1"), e.end))


def no_replace(env=None) -> dict:
    """A push sends the real objects, so nothing here may read a local `git replace` stand-in instead."""
    return dict(os.environ if env is None else env, GIT_NO_REPLACE_OBJECTS="1")


def git(gitdir, *args, env=None, check=True, timeout=300):
    return subprocess.run(["git", "-C", str(gitdir), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="latin1-fallback", env=no_replace(env), check=check, timeout=timeout)


# Content that hides its text from both scans, by its first bytes (never by its name).
PACKED = [(re.compile(rb, re.DOTALL), kind) for rb, kind in (
    (rb"PK\x03\x04|PK\x07\x08", "zip"), (rb"\x1f\x8b", "gzip"), (rb"BZh[1-9](1AY&SY|\x17rE8P\x90)", "bzip2"),
    (rb"\xfd7zXZ\x00", "xz"), (rb"7z\xbc\xaf\x27\x1c", "7z"), (rb"\x28\xb5\x2f\xfd", "zstd"), (rb"Rar!\x1a\x07", "rar"),
    (rb"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),   # old Office, and Office files with a password
    (rb"\x04\x22\x4d\x18|\x02\x21\x4c\x18", "lz4"),     # frame and legacy format
    # .lzma has no magic number: the usual properties byte, a dictionary of 64 kB or more, then the size or "unknown"
    (rb"\x5d\x00\x00..(\xff{8}|.{4}\x00{4})", "lzma"),
    (rb"(\xef\xbb\xbf)?\s*%PDF-", "pdf"))]


def packed_kind(data: bytes) -> str | None:
    """The kind of packed content, or None. Zip and pdf readers accept other bytes in front, so those two are also
    recognised further on; a text file that only mentions %PDF- is not a pdf."""
    for magic, kind in PACKED:
        if magic.match(data):
            return kind
    if b"PK\x05\x06" in data:                                  # end record: every zip has one
        return "zip"
    if b"%PDF-" in data[:1024]:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return "pdf"
        return "pdf" if b"\x00" in data else None
    return None


# tsk-2026-12-22-142 M2: raw binary bytes (images) spell short client terms by chance, so the term filter only gets the
# readable stretches of binary content. gitleaks still reads all of it.
_PRINT = rb"[\t\n\r\x20-\x7e]"
_WIDE = rb"[\t\n\r\x20-\x7e\xa0-\xff]"
READABLE = re.compile(rb"(?:%s|\xc3[\x80-\xbf]){12,}" % _PRINT)          # about one chance run per 250 kB of random bytes
# tsk-2026-12-22-532: the same with UTF-8 letters up to U+017F. Read besides READABLE, never instead of it: such a letter
# next to a word would otherwise become part of it, and a term found before would be missed.
READABLE_UTF8_EXT = re.compile(rb"(?:%s|[\xc3-\xc5][\x80-\xbf]){12,}" % _PRINT)
READABLE_WIDE = [re.compile(rb) for rb in (                              # UTF-16/32 text inside binary content
    rb"(?:%s\x00){4,}" % _WIDE, rb"(?:\x00%s){4,}" % _WIDE, rb"(?:%s\x00\x00\x00){4,}" % _WIDE)]
# tsk-2026-12-22-532: UTF-16/32 runs that also hold Latin Extended-A letters (high byte 01). Read besides READABLE_WIDE,
# never instead of it. Accepted limit: letters above U+017F inside binary content are not seen, because a run with any
# high byte is what random bytes look like. Text files are decoded in full (term_texts) and have no such limit.
_LOW = rb"[\x00-\x7f]"
READABLE_EXT = [(re.compile(rb), codec) for rb, codec in (
    (rb"(?:%s\x00|%s\x01){4,}" % (_WIDE, _LOW), "utf-16-le"),
    (rb"(?:\x00%s|\x01%s){4,}" % (_WIDE, _LOW), "utf-16-be"),
    (rb"(?:%s\x00\x00\x00|%s\x01\x00\x00){4,}" % (_WIDE, _LOW), "utf-32-le"),
    (rb"(?:\x00\x00\x00%s|\x00\x00\x01%s){4,}" % (_WIDE, _LOW), "utf-32-be"))]
# tsk-2026-12-22-149: a shorter string that stands alone between NUL bytes, as a metadata field does. Measured on
# 448 binary files: no extra refusal with the real filter; any run of 8 or more characters gave 13.
# Accepted limit (tsk-2026-12-22-532): a term of 2 or 3 characters inside binary content is seen only as part of a longer
# readable stretch or in git's own text diff. Random and structured bytes spell such terms between NULs by chance.
NUL_FIELD = re.compile(rb"(?<=\x00)%s{4,11}(?=\x00)" % _PRINT)
_CONTROL = bytes(set(range(32)) - set(b"\t\n\f\r")) + b"\x7f"


def is_binary(data: bytes) -> bool:
    """Binary means: NUL bytes and not UTF-16 or UTF-32 text. Text is always read in full. UTF-16 and UTF-32 are
    recognised by a byte order mark, by NULs that are many and nearly all on one side of the byte pairs, by the zero
    byte in every four, or by hardly any control bytes once the NULs are gone (compressed data has one in ten)."""
    nuls = data.count(0)
    if not nuls or data.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
        return False
    if nuls >= 0.04 * len(data) and max(data[0::2].count(0), data[1::2].count(0)) >= 0.95 * nuls:
        return False
    if len(data) % 4 == 0 and any(not data[i::4].strip(b"\x00") for i in (0, 3)):
        return False
    bare = data.replace(b"\x00", b"")
    return len(bare) - len(bare.translate(None, _CONTROL)) > 0.05 * len(bare)


def readable(data: bytes) -> str:
    """The longer readable stretches of binary content."""
    found = READABLE.findall(data) + NUL_FIELD.findall(data)
    found += [x for x in READABLE_UTF8_EXT.findall(data) if b"\xc4" in x or b"\xc5" in x]
    for pattern in READABLE_WIDE:
        found += [x.replace(b"\x00", b"") for x in pattern.findall(data)]
    decoded = (x.decode(codec, "replace") for pattern, codec in READABLE_EXT for x in pattern.findall(data))
    extended = [t for t in decoded if any(ch > "\xff" for ch in t)]
    return "\n".join([*(x.decode("utf-8", "latin1-fallback") for x in found), *extended])


def term_texts(data: bytes) -> list[str]:
    """What the term filter reads of one file that has NUL bytes or a UTF-16 byte order mark."""
    if is_binary(data):
        return [readable(data)]
    # Without its NUL bytes only letters up to U+00FF survive UTF-16 and UTF-32 (tsk-2026-12-22-149), so decode too.
    # The byte order is not guessed: the wrong one gives characters that spell no term.
    return [data.replace(b"\x00", b"").decode("utf-8", "latin1-fallback"),
            *(data.decode(c, "replace") for c in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"))]


def term_diff(gitdir, *args) -> str:
    """A full diff for the term filter, without the lines of a side that is binary (see readable)."""
    def run(*cmd, stdin=None):
        return subprocess.run(["git", "-C", str(gitdir), *cmd], input=stdin, capture_output=True, env=no_replace(),
                              check=True, timeout=300).stdout

    raw = run(args[0], "--no-color", "--full-index", *FULL_DIFF, *args[1:])
    index = re.compile(rb"^index ([0-9a-f]{40,64})\.\.([0-9a-f]{40,64})", re.M)
    shas = sorted({s for pair in index.findall(raw) for s in pair if s.strip(b"0")})
    binary, out_, at = set(), run("cat-file", "--batch", stdin=b"".join(s + b"\n" for s in shas)) if shas else b"", 0
    for sha in shas:
        end = out_.index(b"\n", at)
        head = out_[at:end].split()
        at = end + 1
        if len(head) == 3:                       # "<sha> missing" (a submodule commit) keeps its lines
            data, at = out_[at:at + int(head[2])], at + int(head[2]) + 1
            if head[1] == b"blob" and is_binary(data):
                binary.add(sha)
    kept, old, new, hunk = [], False, False, False
    for line in raw.split(b"\n"):
        if line.startswith(b"diff --git "):
            old = new = hunk = False
        elif line.startswith(b"@@"):
            hunk = True
            if old or new:
                line = b"@@"                     # the rest of this line quotes the old file
        elif hunk:
            side = line[:1]
            if (side == b"-" and old) or (side == b"+" and new) or (side == b" " and (old or new)):
                continue
        elif m := index.match(line):
            old, new = m[1] in binary, m[2] in binary
        kept.append(line)
    return b"\n".join(kept).decode("utf-8", "latin1-fallback")


def new_blobs(gitdir, rng: list[str]) -> list[tuple[str, bytes]]:
    """(path, content) of every file version the push would add to the forge, merges included."""
    listed = git(gitdir, "rev-list", "--objects", "--no-object-names", "--filter=object:type=blob",
                 "--filter-provided-objects", *rng).stdout.split()
    if not listed:
        return []
    names = dict(ln.split(" ", 1) for ln in git(gitdir, "rev-list", "--objects", *rng).stdout.split("\n") if " " in ln)
    raw = subprocess.run(["git", "-C", str(gitdir), "cat-file", "--batch"], input="\n".join(listed).encode() + b"\n",
                         capture_output=True, env=no_replace(), check=True, timeout=300).stdout
    out, at = [], 0
    for sha in listed:
        end = raw.index(b"\n", at)
        head = raw[at:end].decode().split()
        if len(head) != 3 or head[:2] != [sha, "blob"]:
            raise Refused("object %s could not be read (fail closed)" % sha[:12])
        at = end + 1 + int(head[2])
        out.append((names.get(sha, sha), raw[end + 1:at]))
        at += 1
    return out


def load_registry(path=REGISTRY) -> dict:
    return json.loads(pathlib.Path(path).read_text())


def entry_for(reg: dict, repo: str) -> dict:
    matches = [k for k in reg["keys"] if k["repo"].lower() == repo.lower()]
    if len(matches) != 1:
        raise Refused("repo %s has no single entry in deploy-keys.json" % repo)
    e = matches[0]
    if e.get("status") != "active" or not e.get("fingerprint") or not e.get("public_key_id"):
        raise Refused("key for %s is not active in deploy-keys.json (status %s): record the L2 readback first"
                      % (repo, e.get("status")))
    if reg["control_repo"].lower() in {k["repo"].lower() for k in reg["keys"]}:
        raise Refused("control repo %s holds one of our keys; the probe would prove nothing" % reg["control_repo"])
    return e


def key_fingerprint(path: str) -> str:
    out = subprocess.run(["ssh-keygen", "-l", "-E", "sha256", "-f", path], capture_output=True, text=True,
                         timeout=15).stdout.split()
    if len(out) < 2 or not out[1].startswith("SHA256:"):
        raise Refused("cannot read the key fingerprint")
    return out[1]


def agent_fingerprints() -> str:
    return subprocess.run(["ssh-add", "-l", "-E", "sha256"], capture_output=True, text=True, timeout=15).stdout


def check_key(path: str, entry: dict) -> str:
    """L1 hygiene. Returns the public SHA256 fingerprint."""
    if os.path.abspath(os.path.expanduser(path)) != os.path.abspath(os.path.expanduser(entry["key_file"])):
        raise Refused("--key is not the registered key_file for %s" % entry["repo"])
    try:
        st = os.lstat(path)
    except OSError:
        raise Refused("key file missing") from None
    if not stat.S_ISREG(st.st_mode):
        raise Refused("key file is not a regular file (symlink or other)")
    if st.st_uid != os.getuid():
        raise Refused("key file is not owned by this uid")
    if st.st_mode & 0o077:
        raise Refused("key file mode is %o; must be 0600 or tighter" % stat.S_IMODE(st.st_mode))
    fp = key_fingerprint(path)
    if fp != entry["fingerprint"]:
        raise Refused("key fingerprint does not match the registry (L2)")
    if fp in agent_fingerprints():
        raise Refused("key is loaded in ssh-agent (L1 forbids it)")
    return fp


def parse_ref(spec: str) -> tuple[str, str, str]:
    """<ref>=<sha> -> (kind, name, sha). Refuses deletions, tags and other ref namespaces."""
    if "=" not in spec:
        raise Refused("ref must be <ref>=<sha>")
    ref, sha = spec.split("=", 1)
    if ref.startswith("+") or ref.startswith(":") or ":" in ref:
        raise Refused("refspec syntax (+, :) is not accepted; give <branch>=<sha>")
    if sha in ("", ZERO) or set(sha) == {"0"}:
        raise Refused("deletions are refused")
    if not SHA_RE.match(sha):
        raise Refused("sha must be a full 40-hex commit id")
    if ref.startswith("refs/tags/") or ref.startswith("tag:"):
        raise Refused("tags are refused (protected tags have no deploy-key allowlist, T5)")
    if ref.startswith("refs/heads/"):
        ref = ref[len("refs/heads/"):]
    elif ref.startswith("refs/"):
        raise Refused("only refs/heads/* may be pushed")
    if subprocess.run(["git", "check-ref-format", "refs/heads/" + ref], capture_output=True).returncode != 0:
        raise Refused("invalid branch name")
    return "branch", ref, sha


def check_branch_policy(entry: dict, branch: str, rules: list[dict]) -> str:
    if not any(glob_re(p).match(branch) for p in entry.get("allow_branches", [])):
        raise Refused("branch %s is not in allow_branches for %s" % (branch, entry["repo"]))
    rule = first_rule(rules, branch)
    if not rule_allows_deploy_key(rule):
        raise Refused("forge rule %r on %s does not allow deploy keys to push %s" % (rule["name"], entry["repo"], branch))
    return "rule %s allows deploy keys" % (rule["name"] if rule else "none (unprotected)")


def load_inventory():
    spec = importlib.util.spec_from_file_location("forge_inventory", INVENTORY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_inventory(forge: Forge, reg: dict) -> str:
    """K1 a+b at push time: refuse on any unexpected write key on a registry repo or a key reused across repos."""
    found = load_inventory().key_findings(reg, forge.deploy_keys())
    if found:
        raise Refused("forge inventory %s: %s (revoke runbook docs/runbooks/forge-deploy-key-revoke.md)"
                      % (found[0]["check"], found[0]["evidence"][:200]))
    return "K1a+K1b clean (%d registry repos)" % len(reg["keys"])


def scan_client_terms(text: str, filter_bin: str, terms_path: str) -> bool:
    """True when clean. Raises Refused (fail closed) when the fence cannot load. Never says which term."""
    p = pathlib.Path(filter_bin) / "client_filter.py"
    if not p.is_file():
        raise Refused("client filter missing (fail closed)")
    spec = importlib.util.spec_from_file_location("client_filter", p)
    cf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cf)
    try:
        terms = cf.load_terms(terms_path)
        return not cf.hits(text, terms)
    except cf.FenceError:
        raise Refused("client term fence did not load (fail closed)") from None


def run_gitleaks(mode: str, args: list[str], **kw) -> subprocess.CompletedProcess:
    """Every gitleaks call. The pusher writes what is scanned, so nothing of theirs can vouch for it: inline allow
    comments are ignored, the config is our own (default rules; beats the environment and the source's
    .gitleaks.toml) and the working directory and ignore path are an empty directory (no .gitleaksignore)."""
    with tempfile.TemporaryDirectory() as empty:
        config = os.path.join(empty, "default-rules.toml")
        pathlib.Path(config).write_text("[extend]\nuseDefault = true\n")
        return subprocess.run(["gitleaks", mode, "--no-banner", "--no-color", "--redact", "--exit-code", "1",
                               "--ignore-gitleaks-allow", "--config", config, "--gitleaks-ignore-path", empty, *args],
                              capture_output=True, text=True, timeout=600, cwd=empty, env=no_replace(), **kw)


def scan_gitleaks_text(text: str) -> bool:
    """True when clean: gitleaks over a text on stdin (a merge commit's diff, or content without its NUL bytes).
    Exit 0 counts only when gitleaks also says that it scanned bytes (fail closed)."""
    # The leading newline: gitleaks skips input that starts like a document or an archive (measured: %PDF-, PK).
    r = run_gitleaks("stdin", ["--log-level", "info"], input="\n" + text)
    if r.returncode == 1:
        return False
    if r.returncode != 0:
        raise Refused("gitleaks stdin errored (exit %d; fail closed)" % r.returncode)
    if not re.search(r"scanned ~[1-9]\d* bytes", re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)):
        raise Refused("gitleaks stdin did not say it scanned anything (fail closed)")
    return True


def scan_gitleaks(gitdir, log_opts: str, expected_commits: int) -> bool:
    """True when clean. gitleaks 8.30 exits 0 with "0 commits scanned" when git log fails (measured 2026-11-27),
    so the scanned count must equal the range size and any ERR line refuses (fail closed).
    The source is the common git dir, not the work tree: gitleaks also reads .gitleaksignore from the source."""
    common = git(gitdir, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    r = run_gitleaks("git", ["--log-level", "info", "--log-opts", " ".join([*FULL_DIFF, log_opts]), common])
    out = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)
    if r.returncode == 1:
        return False
    if r.returncode != 0 or re.search(r"\bERR\b", out):
        raise Refused("gitleaks errored (exit %d; fail closed)" % r.returncode)
    m = re.search(r"(\d+) commits? scanned", out)
    if not m or int(m.group(1)) != expected_commits:
        raise Refused("gitleaks scanned %s commits, range has %d (fail closed)" % (m.group(1) if m else "?",
                                                                                  expected_commits))
    return True


def gitleaks_commits(gitdir, rng: list[str]) -> int:
    """How many commits of the range gitleaks will say it scanned: those with a hunk in a file that is not deleted.
    A commit that only deletes, renames, changes a mode or is empty adds nothing and is not counted
    (measured with gitleaks 8.30.1, tsk-2026-12-22-532)."""
    raw = subprocess.run(["git", "-C", str(gitdir), "log", "-p", "-U0", "--no-merges", "--format=%x01%H", "--no-color",
                          *FULL_DIFF, *rng], capture_output=True, env=no_replace(), check=True, timeout=300).stdout
    counted, commit, deleted = set(), None, False
    for line in raw.split(b"\n"):
        if line.startswith(b"\x01"):
            commit = line
        elif line.startswith(b"diff --git "):
            deleted = False
        elif line.startswith(b"deleted file mode "):
            deleted = True
        elif line.startswith(b"@@") and not deleted:
            counted.add(commit)
    return len(counted)


# go.sum hashes and npm integrity values, at their exact lengths. Next to a module name with "secret", "token" or
# "auth" in it, a go.sum hash reads as a key to gitleaks, which is why its default rules skip the whole file.
CHECKSUM = re.compile(r"(?<![\w+/])(?:h1:[A-Za-z0-9+/]{43}=|sha1-[A-Za-z0-9+/]{27}=|sha256-[A-Za-z0-9+/]{43}="
                      r"|sha384-[A-Za-z0-9+/]{64}|sha512-[A-Za-z0-9+/]{86}==)(?![\w+/=])")


def scan_gitleaks_added(gitdir, rng: list[str]) -> bool:
    """True when clean: the lines that the range adds (merges are scanned on their own), without any path, so that no
    path exception of gitleaks' default rules applies (tsk-2026-12-22-149). Read as bytes and split on newlines only:
    a lone CR would otherwise start a line without its "+"."""
    raw = subprocess.run(["git", "-C", str(gitdir), "log", "-p", "--no-merges", "--format=", "--no-color", *FULL_DIFF,
                          *rng], capture_output=True, env=no_replace(), check=True, timeout=300).stdout
    added, hunk = [], False
    for line in raw.split(b"\n"):
        if line.startswith((b"diff --git ", b"@@")):
            hunk = line.startswith(b"@@")
            added.append(b"")
        elif hunk and line.startswith(b"+"):
            added.append(line[1:])
    text = CHECKSUM.sub("", b"\n".join(added).decode("utf-8", "latin1-fallback"))
    return not text.strip() or scan_gitleaks_text(text)


def control_probe(forge: Forge, reg: dict, gitdir, sha: str, public_key_id) -> str:
    """Write probe with the key against the control repo; must be refused by Forgejo naming our key id."""
    r = git(gitdir, "push", "--dry-run", "--porcelain", "--no-follow-tags", forge.url(reg["control_repo"]),
            "%s:refs/heads/forge-push-probe" % sha, env=forge.env(), check=False, timeout=60)
    if r.returncode == 0:
        raise Refused("CONTROL PROBE ACCEPTED: the key can write %s; L7 revoke trigger, revoke now "
                      "(docs/runbooks/forge-deploy-key-revoke.md)" % reg["control_repo"])
    m = PROBE_RE.search(r.stderr)
    if not m:
        raise Refused("control probe gave no Forgejo refusal (network or host key?); fail closed")
    if str(m.group(1)) != str(public_key_id):
        raise Refused("control probe names key id %s, registry says %s (L2 mismatch)" % (m.group(1), public_key_id))
    return "refused (key %s)" % m.group(1)


def l4_command(ops_cli) -> tuple[list[str], dict]:
    """The default ops CLI (the clone's own) is replaced by opslog.sh in the opslog worktree; an explicit --ops-cli
    (tests, other clones) is used as given. A missing opslog.sh fails closed, never a local write."""
    env = {k: v for k, v in os.environ.items() if k != "OPS_OPSLOG_REDIRECTED"}
    if pathlib.Path(ops_cli).resolve() == OPS_CLI.resolve():
        if not os.access(OPSLOG_SH, os.X_OK):
            print("L4 LINE NOT WRITTEN: %s missing or not executable (log writes go only via opslog.sh)" % OPSLOG_SH)
            raise SystemExit(1)
        return [str(OPSLOG_SH)], env
    return [sys.executable, str(ops_cli)], env


def write_line(ops_cli, chg: str, actor: str, payload: dict) -> None:
    """L4: exactly one change-log line per invocation, written by this script."""
    cmd, env = l4_command(ops_cli)
    local = pathlib.Path(ops_cli).resolve().parent.joinpath("changes.jsonl")
    before = local.read_bytes() if local.exists() else None
    r = subprocess.run([*cmd, "change", "event", chg, "executed", "--actor", actor,
                        "--payload-json", json.dumps(payload, sort_keys=True)], capture_output=True, text=True,
                       timeout=300, env=env)
    if r.returncode != 0:
        print("L4 LINE NOT WRITTEN: %s" % r.stderr.strip()[:200])
        raise SystemExit(1)
    if cmd == [str(OPSLOG_SH)]:
        after = local.read_bytes() if local.exists() else None
        if after != before:
            print("L4 LINE LANDED IN THE CLONE (%s), not via opslog: drain it with opslog.sh" % local)
            raise SystemExit(1)
        print("L4 line written via %s" % OPSLOG_SH)
        return
    print("L4 line written to %s" % local)


def run(a, forge_factory=Forge, registry_path=REGISTRY) -> tuple[dict, int]:
    payload = {"kind": "forge-deploy-key-push", "regime": "AGR-109: tests are the gate", "repo": a.repo,
               "ref": a.ref, "dry_run": bool(a.dry_run), "checks": {}, "ts_start": now()}
    c = payload["checks"]
    try:
        reg = load_registry(registry_path)
        entry = entry_for(reg, a.repo)
        payload["public_key_id"] = entry["public_key_id"]
        payload["deploy_key_id"] = entry.get("deploy_key_id")
        forge = forge_factory(reg, os.path.expanduser(a.key))
        payload["key_fp"] = c["key"] = check_key(os.path.expanduser(a.key), entry)
        _, branch, sha = parse_ref(a.ref)
        payload.update(branch=branch, new=sha)
        if git(a.gitdir, "cat-file", "-e", sha + "^{commit}", check=False).returncode != 0:
            raise Refused("commit %s is not in %s" % (sha, a.gitdir))
        if git(a.gitdir, "config", "--get-regexp", r"^url\.", check=False).stdout.strip():
            raise Refused("git dir has url.*.insteadOf rewrites; refusing (the push URL must be the forge)")
        c["rules"] = check_branch_policy(entry, branch, forge.rules(a.repo))
        c["inventory"] = check_inventory(forge, reg)
        ns = "refs/forge-push/%s" % a.repo.lower()
        f = git(a.gitdir, "fetch", "--no-tags", "--quiet", forge.url(a.repo), "+refs/heads/*:%s/*" % ns,
                env=forge.env(), check=False, timeout=300)
        if f.returncode != 0:
            raise Refused("fetch with the key failed: %s" % (f.stderr.strip().splitlines() or ["?"])[-1][:160])
        old = git(a.gitdir, "rev-parse", "--verify", "--quiet", "%s/%s" % (ns, branch), check=False).stdout.strip()
        payload["old"] = old or None
        if old == sha:
            raise Refused("remote %s is already at %s; nothing to push" % (branch, sha[:12]))
        if old and git(a.gitdir, "merge-base", "--is-ancestor", old, sha, check=False).returncode != 0:
            raise Refused("non-fast-forward: %s is not an ancestor of %s; force pushes are refused" % (old[:12], sha[:12]))
        c["ff"] = "fast-forward" if old else "new branch"
        rng = [sha, "--not", "--glob=%s/*" % ns]
        commits = git(a.gitdir, "rev-list", *rng).stdout.split()
        payload["commits"] = len(commits)
        merges = git(a.gitdir, "rev-list", "--merges", *rng).stdout.split()
        # `git log -p` shows no diff for a merge commit, so a conflict resolution would pass both scans unseen:
        # scan each merge against its first parent too (chg-2026-12-20-032, fail closed).
        merge_diffs = [git(a.gitdir, "diff", "--no-color", *FULL_DIFF, m + "^1", m).stdout for m in merges]
        messages = git(a.gitdir, "log", "--no-color", "--format=%H%n%an <%ae>%n%cn <%ce>%n%B", *rng).stdout
        # Also the diffs as main reads them (no --text): git and is_binary disagree on what is binary (a log with
        # colour codes and a late NUL), so this scan never sees less than git's own text diff.
        as_git = [git(a.gitdir, "log", "-p", "--format=", "--no-color", "--no-ext-diff", *rng).stdout,
                  *(git(a.gitdir, "diff", "--no-color", "--no-ext-diff", m + "^1", m).stdout for m in merges)]
        text = "\n".join([branch, messages, term_diff(a.gitdir, "log", "-p", "--format=", *rng),
                          *(term_diff(a.gitdir, "diff", m + "^1", m) for m in merges), *as_git])
        # UTF-16 and other content with NUL bytes is unreadable to both scans as it stands: read it without them too.
        blobs = new_blobs(a.gitdir, rng)
        no_nul = "\n".join(d.replace(b"\x00", b"").decode("utf-8", "latin1-fallback") for _, d in blobs if b"\x00" in d)
        for_terms = (t for _, d in blobs if b"\x00" in d or d.startswith((b"\xff\xfe", b"\xfe\xff"))
                     for t in term_texts(d))
        text = "\n".join([text, *(path for path, _ in blobs), *for_terms])
        if not scan_client_terms(text, a.client_filter_bin, a.client_terms):
            c["client_terms"] = "HIT"
            raise Refused("client term filter hit (AGR-073; boolean only, nothing pushed)")
        c["client_terms"] = "clean"
        # After the term filter, so a path printed here has passed it.
        packed = [(path, kind) for path, data in blobs if (kind := packed_kind(data))]
        if packed:
            c["packed"] = "FOUND (%d)" % len(packed)
            raise Refused("packed content that the scans cannot read (nothing pushed): "
                          + ", ".join("%s (%s)" % x for x in packed[:10]))
        c["packed"] = "none"
        plain = len(commits) - len(merges)  # merges carry no diff in `git log -p`; they are scanned below
        if plain and not scan_gitleaks(a.gitdir, " ".join(rng), gitleaks_commits(a.gitdir, rng)):
            c["gitleaks"] = "LEAK"
            raise Refused("gitleaks found a leak in the range (nothing pushed)")
        if plain and not scan_gitleaks_added(a.gitdir, rng):
            c["gitleaks"] = "LEAK"
            raise Refused("gitleaks found a leak in the added lines, read without their path (nothing pushed)")
        for md in merge_diffs:
            if md.strip() and not scan_gitleaks_text(md):
                c["gitleaks"] = "LEAK"
                raise Refused("gitleaks found a leak in a merge commit's own changes (nothing pushed)")
        if no_nul.strip() and not scan_gitleaks_text(no_nul):
            c["gitleaks"] = "LEAK"
            raise Refused("gitleaks found a leak in content with NUL bytes, such as UTF-16 (nothing pushed)")
        c["gitleaks"] = "clean" + (" (%d merge diffs vs first parent)" % len(merges) if merges else "")
        c["control_probe"] = control_probe(forge, reg, a.gitdir, sha, entry["public_key_id"])
        refspec = "%s:refs/heads/%s" % (sha, branch)
        p = git(a.gitdir, "push", "--porcelain", "--no-follow-tags", *(["--dry-run"] if a.dry_run else []),
                forge.url(a.repo), refspec, env=forge.env(), check=False, timeout=300)
        payload["push_exit"] = p.returncode
        payload["push_line"] = next((ln for ln in p.stdout.splitlines() if ln.startswith(("=", " ", "*", "!", "+", "-"))
                                     and "refs/heads/" in ln), "")[:200]
        if p.returncode != 0:
            last = (p.stderr.strip().splitlines() or ["?"])[-1][:200]
            raise Refused("push refused by the forge: %s" % last)
        if a.dry_run:
            payload["result"] = "DRY-RUN-OK"
            return payload, 0
        payload["ts_push"] = now()
        got = None
        for _ in range(10):
            got = forge.readback(a.repo, branch, entry.get("readback", "push-key"))
            if got == sha:
                break
            time.sleep(3)
        payload["readback"] = "MATCH" if got == sha else "MISMATCH (%s)" % (got or "absent")
        payload["readback_via"] = entry.get("readback", "push-key")
        ok = got == sha
        payload["result"] = "PUSHED" if ok else "PUSHED-READBACK-MISMATCH"
        return payload, 0 if ok else 1
    except Refused as e:
        payload["result"] = "REFUSED"
        payload["reason"] = str(e)
        return payload, 1
    except Exception as e:  # noqa: BLE001 - any failure is FAILED, still one line
        payload["result"] = "FAILED"
        payload["reason"] = "%s: %s" % (e.__class__.__name__, str(e)[:160])
        return payload, 1


def main(argv=None, forge_factory=Forge, registry_path=REGISTRY) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("chg")
    ap.add_argument("repo")
    ap.add_argument("gitdir")
    ap.add_argument("ref", help="<branch>=<40-hex sha>")
    ap.add_argument("--key", required=True, help="private key file of this repo's deploy key (registry key_file)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--actor", default="k8s-engineer")
    ap.add_argument("--ops-cli", default=str(OPS_CLI))
    ap.add_argument("--client-filter-bin", default=os.path.expanduser("~/pka-chase/bin"))
    ap.add_argument("--client-terms", default=None,
                    help="v2 keyed term file (default $PKA_CHASE_TERMS_SCAN, else %s)" % DEFAULT_CLIENT_TERMS)
    a = ap.parse_args(argv)
    if not a.client_terms:
        a.client_terms = os.environ.get("PKA_CHASE_TERMS_SCAN") or os.path.expanduser(DEFAULT_CLIENT_TERMS)
    if not CHG_RE.match(a.chg):
        print("REFUSED: chg id required (chg-YYYY-MM-DD-NNN); no line written")
        return 1
    if "/" not in a.repo or not all(NAME_RE.match(p) for p in a.repo.split("/", 1)):
        print("REFUSED: repo must be <owner>/<repo>; no line written")
        return 1
    l4_command(a.ops_cli)    # preflight: no opslog.sh means no push (a push without its L4 line is the defect)
    payload, rc = run(a, forge_factory, registry_path)
    payload["ts_end"] = now()
    print("%s %s %s %s" % (payload.get("result"), a.repo, payload.get("branch", a.ref),
                           payload.get("reason") or payload.get("readback", "")))
    for k, v in payload["checks"].items():
        print("  %-14s %s" % (k, v))
    write_line(a.ops_cli, a.chg, a.actor, payload)
    return rc


if __name__ == "__main__":
    sys.exit(main())
