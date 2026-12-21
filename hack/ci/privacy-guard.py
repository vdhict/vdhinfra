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
  - ops/changes.jsonl and ops/evidence/ are skipped for now: the ops log writes there automatically.
    Tracked on vault card tsk-2026-12-21-118 (publieke repo vdhinfra: apparaat- en persoonsgegevens).
"""
import ipaddress
import re
import subprocess
import sys

SKIP_PREFIXES = ("ops/evidence/",)
SKIP_FILES = ("ops/changes.jsonl",)

MAC_RE = re.compile(r"(?<![0-9A-Fa-f:.\-])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![0-9A-Fa-f]|[:\-][0-9A-Fa-f])")
IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
IPV6_RE = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
VERSION_CTX = re.compile(r"(version|tag|rev|release|ver|v)[\s:=\"'@-]*$", re.I)
OK_RE = re.compile(r"privacy-ok:(.*)")

RESOLVERS_V4 = {"1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112",
                "208.67.222.222", "208.67.220.220", "94.140.14.14", "94.140.15.15", "1.1.1.2", "1.0.0.2",
                "162.159.200.1", "162.159.200.123"}  # last two: time.cloudflare.com (NTP)
RESOLVERS_V6 = {"2606:4700:4700::1111", "2606:4700:4700::1001", "2001:4860:4860::8888",
                "2001:4860:4860::8844", "2620:fe::fe", "2620:fe::9", "2620:119:35::35"}
MAC_EXAMPLE_PREFIXES = ("00:00:5e:00:53", "00:00:5e:00:01", "00:11:22:33:44", "aa:bb:cc:dd:ee",
                        "de:ad:be:ef", "01:23:45:67:89", "12:34:56:78:9a", "00:00:00:00:00", "ff:ff:ff:ff:ff")
MAC_EXAMPLE_ALL = {"aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66", "01:23:45:67:89:ab", "12:34:56:78:9a:bc"}


def mac_ok(raw):
    m = raw.lower().replace("-", ":")
    return (m.startswith(("33:33:", "01:00:5e:")) or m in MAC_EXAMPLE_ALL
            or m.startswith(MAC_EXAMPLE_PREFIXES) or len(set(m.split(":"))) == 1)


def kinds_in_line(line):
    found = []
    for m in MAC_RE.finditer(line):
        if not mac_ok(m.group(0)):
            found.append("mac")
    for m in IPV4_RE.finditer(line):
        raw = m.group(0)
        if VERSION_CTX.search(line[:m.start()]):
            continue
        try:
            ip = ipaddress.IPv4Address(raw)
        except ValueError:
            continue
        if raw in RESOLVERS_V4 or ip.is_multicast or not ip.is_global:
            continue
        found.append("ipv4")
    for m in IPV6_RE.finditer(line):
        raw = m.group(0)
        if ":" not in raw.strip(":") and "::" not in raw:
            continue
        try:
            ip = ipaddress.IPv6Address(raw)
        except ValueError:
            continue
        if ip not in ipaddress.IPv6Network("2000::/3") or ip in ipaddress.IPv6Network("2001:db8::/32"):
            continue
        if ip == ipaddress.IPv6Address("2000::"):  # the name of the whole global range (2000::/3), not a host or prefix
            continue
        if str(ip) in {str(ipaddress.IPv6Address(r)) for r in RESOLVERS_V6}:
            continue
        found.append("ipv6")
    return found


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
