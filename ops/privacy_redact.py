#!/usr/bin/env python3
"""privacy_redact: the one home of the detector for device and location identifiers in this PUBLIC repo (SSOT).

Used by hack/ci/privacy-guard.py (fails a PR that ADDS such an identifier), by ops/ops (redacts on write, so the ops
change and incident logs never take a raw MAC or public IP) and by `ops redact` (a filter for evidence files).
Stdlib only, no printing of values.

Kinds:
  mac      MAC addresses (example/documentation ranges, multicast 33:33 and 01:00:5e, all-zero and all-ff excepted)
  ipv4     public IPv4 (private, loopback, link-local, CGNAT, documentation, multicast and well-known resolvers
           excepted; a number preceded by v/version/tag/rev/release is a version, not an address)
  ipv6     global IPv6 (outside 2000::/3, documentation 2001:db8::/32 and well-known resolvers excepted)

The real identifiers of CMDB devices are not lost: they live in the SOPS file ops/cmdb-devices.sops.yaml (decrypt with
the cluster age key, `ops cmdb private <id>`), the public tree carries the placeholders below.
"""
import ipaddress
import re

MAC_RE = re.compile(r"(?<![0-9A-Fa-f:.\-])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![0-9A-Fa-f]|[:\-][0-9A-Fa-f])")
IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
IPV6_RE = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
VERSION_CTX = re.compile(r"(version|tag|rev|release|ver|v)[\s:=\"'@-]*$", re.I)

RESOLVERS_V4 = {"1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "149.112.112.112",
                "208.67.222.222", "208.67.220.220", "94.140.14.14", "94.140.15.15", "1.1.1.2", "1.0.0.2",
                "162.159.200.1", "162.159.200.123"}  # last two: time.cloudflare.com (NTP)
RESOLVERS_V6 = {"2606:4700:4700::1111", "2606:4700:4700::1001", "2001:4860:4860::8888",
                "2001:4860:4860::8844", "2620:fe::fe", "2620:fe::9", "2620:119:35::35"}
MAC_EXAMPLE_PREFIXES = ("00:00:5e:00:53", "00:00:5e:00:01", "00:11:22:33:44", "aa:bb:cc:dd:ee",
                        "de:ad:be:ef", "01:23:45:67:89", "12:34:56:78:9a", "00:00:00:00:00", "ff:ff:ff:ff:ff")
MAC_EXAMPLE_ALL = {"aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66", "01:23:45:67:89:ab", "12:34:56:78:9a:bc"}

TOKENS = {"mac": "[mac-redacted]", "ipv4": "[ip-redacted]", "ipv6": "[ip-redacted]"}
_V6_RESOLVERS_NORM = {str(ipaddress.IPv6Address(r)) for r in RESOLVERS_V6}


def mac_ok(raw):
    m = raw.lower().replace("-", ":")
    return (m.startswith(("33:33:", "01:00:5e:")) or m in MAC_EXAMPLE_ALL
            or m.startswith(MAC_EXAMPLE_PREFIXES) or len(set(m.split(":"))) == 1)


def spans_in_line(line):
    """[(kind, start, end)] of every identifier in one line (the matched text itself is never returned)."""
    found = []
    for m in MAC_RE.finditer(line):
        if not mac_ok(m.group(0)):
            found.append(("mac", m.start(), m.end()))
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
        found.append(("ipv4", m.start(), m.end()))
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
        if str(ip) in _V6_RESOLVERS_NORM:
            continue
        found.append(("ipv6", m.start(), m.end()))
    return found


def kinds_in_line(line):
    return [k for k, _, _ in spans_in_line(line)]


def redact_text(text):
    """Return (text with every identifier replaced by its placeholder, number replaced). Idempotent."""
    out, n = [], 0
    for line in text.split("\n"):
        spans = sorted(spans_in_line(line), key=lambda s: s[1])
        if spans:
            parts, pos = [], 0
            for kind, a, b in spans:
                if a < pos:
                    continue
                parts.append(line[pos:a])
                parts.append(TOKENS[kind])
                pos = b
                n += 1
            parts.append(line[pos:])
            line = "".join(parts)
        out.append(line)
    return "\n".join(out), n


def redact_obj(obj):
    """Return (copy of a JSON-like object with every string value and key redacted, number replaced)."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        res, n = [], 0
        for x in obj:
            y, k = redact_obj(x)
            res.append(y)
            n += k
        return res, n
    if isinstance(obj, dict):
        res, n = {}, 0
        for key, x in obj.items():
            if isinstance(key, str):
                key, k0 = redact_text(key)
                n += k0
            y, k = redact_obj(x)
            res[key] = y
            n += k
        return res, n
    return obj, 0
