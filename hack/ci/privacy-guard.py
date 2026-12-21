#!/usr/bin/env python3
"""privacy-guard: fail a PR that ADDS device or location identifiers to this PUBLIC repo.

Usage: privacy-guard.py BASE HEAD   (looks only at lines added between merge-base(BASE, HEAD) and HEAD,
so cases already on main never block).

Kinds detected (stdlib only):
  mac      MAC addresses (example/documentation ranges, multicast 33:33 and 01:00:5e, all-zero and all-ff excepted)
  ipv4     public IPv4 (private, loopback, link-local, CGNAT, documentation, multicast and well-known resolvers
           excepted; a number preceded by v/version/tag/rev/release is a version, not an address)
  ipv6     global IPv6 (outside 2000::/3, documentation 2001:db8::/32 and well-known resolvers excepted)

Output is public CI output: only file, line number and kind are printed, NEVER the matched value.

Exception: a comment `privacy-ok: <reason>` on the same line or on the line directly above. Without a reason
the exception itself is a finding (kind privacy-ok-without-reason).

NOT covered (known gaps):
  - Dates or periods of absence (holidays, "away from X to Y") cannot be recognised reliably; left out on purpose.
  - Family names, and device serial numbers: a list of names must not live in this public repo, so these need a
    LOCAL check (pre-commit or a vault-side scan) outside CI.
  - ops/changes.jsonl, ops/incidents.jsonl and ops/evidence/ are scanned like everything else since the redact-on-write
    in ops/ops (`ops redact` for evidence). Lines pushed straight to main by hack/ops/opslog.sh never pass this PR check;
    ops/ops redacts them on write (card tsk-2026-12-21-118).
"""
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ops"))
# The detector (patterns, example ranges, resolvers) lives in ops/privacy_redact.py: one home, shared with `ops`.
from privacy_redact import kinds_in_line  # noqa: E402

SKIP_PREFIXES = ()
SKIP_FILES = ()
OK_RE = re.compile(r"privacy-ok:(.*)")


def check_line(line, prev_line=""):
    """Return the list of finding kinds for one added line (prev_line: the added line directly above)."""
    kinds = kinds_in_line(line)
    ok = None
    for src in (line, prev_line):
        m = OK_RE.search(src or "")
        if m:
            ok = m.group(1).strip(" \t*/-#>\"'")
            break
    if ok is None:
        return kinds
    if len(ok) < 3:
        return ["privacy-ok-without-reason"]
    return []


def skipped(path):
    return path in SKIP_FILES or path.startswith(SKIP_PREFIXES)


def scan_diff(text):
    """Parse `git diff -U0` text; return [(file, lineno, kind)] for added lines only."""
    out, path, lineno, prev = [], None, 0, ("", -5)
    for raw in text.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
            continue
        if raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            lineno = int(m.group(1)) if m else 0
            prev = ("", -5)
            continue
        if raw.startswith("+") and path and not skipped(path):
            body = raw[1:]
            for kind in check_line(body, prev[0] if prev[1] == lineno - 1 else ""):
                out.append((path, lineno, kind))
            prev = (body, lineno)
            lineno += 1
    return out


def main(argv):
    if len(argv) != 3:
        print("usage: privacy-guard.py BASE HEAD", file=sys.stderr)
        return 2
    diff = subprocess.run(["git", "-c", "core.quotepath=off", "diff", "-U0", "--no-color", "--no-ext-diff",
                           "--diff-filter=ACMR", f"{argv[1]}...{argv[2]}"],
                          capture_output=True, text=True, errors="replace", check=True).stdout
    findings = scan_diff(diff)
    for path, lineno, kind in findings:
        print(f"{path}:{lineno}: {kind}")
        print(f"::error file={path},line={lineno}::privacy-guard: {kind} (value not shown; add `privacy-ok: <reason>` only if intended)")
    print(f"privacy-guard: {len(findings)} new finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
