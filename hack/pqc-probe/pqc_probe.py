#!/usr/bin/python3
"""Weekly post-quantum (PQ) probe for the home network (chg-2026-12-03-004 item 6).

Run as: /usr/bin/python3 -I hack/pqc-probe/pqc_probe.py   (stdlib only, Python 3.9 compatible)

It measures, from the Mini, whether each endpoint in endpoints.tsv still negotiates a post-quantum hybrid key exchange
(TLS group X25519MLKEM768, SSH kex mlkem768x25519-sha256 or sntrup761x25519-sha512), compares against what the row
expects, writes write-once evidence, and on a deviation opens a card (Alertmanager v4 webhook to alert-cards) and sends
one low-priority team push. LAN probing shells out to openssl, nc and ssh (macOS local-network privacy allows those
binaries, not Python sockets). See README.md.

Exit codes: 0 all pass, 1 any deviation, 3 refused (quiet hours 23:00 to 07:00 local, unless forced), 2 usage error.
"""
import argparse
import concurrent.futures
import contextvars
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

OPENSSL = "/opt/homebrew/bin/openssl"
SSH = "/usr/bin/ssh"
NC = "/usr/bin/nc"
CURL = "/usr/bin/curl"
TAILSCALE_CANDIDATES = ("/opt/homebrew/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                        "/usr/local/bin/tailscale")
WG_HYBRID = ("wireguard_handshake_hybrid_initiator_completed", "wireguard_handshake_hybrid_responder_completed")
WG_CLASSIC = ("wireguard_handshake_initiator_completed", "wireguard_handshake_responder_completed")
def _newest_kubectl():
    """The newest kubectl binary under the mise installs (the shim needs a project dir and fails under ssh or launchd)."""
    base = os.path.expanduser("~/.local/share/mise/installs/aqua-kubernetes-kubernetes-kubectl")
    best = None
    try:
        for v in os.listdir(base):
            parts = v.split(".")
            exe = os.path.join(base, v, "kubectl")
            if len(parts) == 3 and all(x.isdigit() for x in parts) and os.access(exe, os.X_OK):
                key = tuple(int(x) for x in parts)
                if best is None or key > best[0]:
                    best = (key, exe)
    except OSError:
        pass
    return best[1] if best else os.path.expanduser("~/.local/share/mise/shims/kubectl")


KUBECTL = _newest_kubectl()
PKA_ALERT = os.path.expanduser("~/pka-alert/bin/pka-alert")
CONTROL = ("172.16.2.241", 443)
PQ_TLS = "X25519MLKEM768"
PQ_SSH = ("mlkem768x25519-sha256", "sntrup761x25519-sha512")
SSH_FORCED = "mlkem768x25519-sha256"
TLS_EXPECTS = ("pq", "classic-accepted", "plain")
SSH_EXPECTS = ("ssh-pq", "ssh-classic-accepted")
TLSISH_PORTS = {443, 5001, 6443, 8443, 9443, 10250, 2379, 2380, 50000}
MAX_THREADS = 6
DEFAULT_CARD_URL = "http://172.16.2.201:9877/alertmanager"
DEFAULT_TOKEN_FILE = "~/.config/pka-alert/cards-token"
DEFAULT_STATE = "~/.local/state/pqc-probe/state.json"
EVIDENCE_REL = os.path.join("ops", "evidence", "pqc-probe")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ERROR = "ERROR"
PASS, FAIL, UNCLASSIFIED, BLIND = "PASS", "FAIL", "UNCLASSIFIED", "BLIND"
RESTART = "RESTART"  # tailnet: tailscaled restarted, so there is no increase to judge (a deviation, never a pass)


# ---------------------------------------------------------------- process helper (patched in tests)

class QuietHours(Exception):
    pass


_local_clock = contextvars.ContextVar("local_clock", default=None)


def seconds_available():
    clock = _local_clock.get()
    if clock is None:
        return None
    now = clock()
    if quiet_hours(now):
        raise QuietHours
    return (now.replace(hour=23, minute=0, second=0, microsecond=0) - now).total_seconds()


def checked_cmd(cmd, timeout, **kwargs):
    remaining = seconds_available()
    limited = remaining is not None and remaining <= timeout
    result = run_cmd(cmd, remaining if limited else timeout, **kwargs)
    if limited and result[0] == -1:
        raise QuietHours
    seconds_available()
    return result


def run_cmd(cmd, timeout, input_text=None, merge_stderr=True):
    """Run a command, return (returncode, combined output). rc -1 = timeout, -2 = cannot start."""
    try:
        p = subprocess.run(cmd, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
                           universal_newlines=True, errors="replace", timeout=timeout,
                           stdin=None if input_text is not None else subprocess.DEVNULL)
        return p.returncode, p.stdout or ""
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return -1, out
    except OSError as e:
        return -2, "cannot start %s: %s" % (os.path.basename(cmd[0]), e.__class__.__name__)


# ---------------------------------------------------------------- parsing

def parse_tls(text):
    """Parse `openssl s_client` text -> {'tls': bool, 'group': str or None}."""
    proto = re.search(r"^\s*Protocol[ \t]*:[ \t]*(TLSv[0-9.]+)\b", text, re.M)
    cipher_none = re.search(r"Cipher is \(NONE\)|^\s*Cipher\s*:\s*(0000|\(NONE\))\s*$", text, re.M)
    tls = bool(proto) and not cipher_none
    group = None
    m = re.search(r"Negotiated TLS1\.3 group:[ \t]*([A-Za-z0-9_-]+)", text)
    if m:
        group = m.group(1)
    else:
        m = re.search(r"(?:Peer|Server) Temp Key:[ \t]*([A-Za-z0-9_\-]+)", text)
        if m:
            group = m.group(1)
    return {"tls": tls, "group": group if tls else None}


def parse_ssh_kex(text):
    """Parse `ssh -vv` text -> negotiated kex algorithm, or None."""
    m = re.search(r"kex: algorithm:[ \t]*([A-Za-z0-9][A-Za-z0-9_.@+-]*)[ \t]*$", text, re.M)  # "(no match)" on a failed negotiation is not a kex
    return m.group(1) if m else None


def ssh_banner_seen(text):
    return "Remote protocol version" in text or parse_ssh_kex(text) is not None


def openssl_ok(version_text):
    """True when the `openssl version` text names OpenSSL >= 3.5."""
    m = re.match(r"\s*OpenSSL\s+(\d+)\.(\d+)", version_text or "")
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2))) >= (3, 5)


def is_pq_group(g):
    return bool(g) and "MLKEM" in g.upper()


# ---------------------------------------------------------------- endpoints

def load_endpoints(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 5:
                raise ValueError("%s:%d: need name, host, port, sni, expect" % (path, ln))
            name, host, port, sni, expect = [p.strip() for p in parts[:5]]
            note = parts[5].strip() if len(parts) > 5 else ""
            if expect not in TLS_EXPECTS + SSH_EXPECTS:
                raise ValueError("%s:%d: unknown expect %r" % (path, ln, expect))
            rows.append({"name": name, "host": host, "port": int(port), "sni": sni, "expect": expect,
                         "note": note, "kind": "ssh" if expect in SSH_EXPECTS else "tls"})
    if not rows:
        raise ValueError("no endpoints in %s" % path)
    names = [r["name"] for r in rows]
    if len(set(names)) != len(names):
        raise ValueError("duplicate endpoint names in %s" % path)
    return rows


# ---------------------------------------------------------------- probes

def tcp_open(host, port, timeout=3):
    rc, _ = checked_cmd([NC, "-z", "-G", str(timeout), "-w", str(timeout), host, str(port)], timeout + 3)
    return rc == 0 if rc in (0, 1) else None


def measurement_error(rc):
    if rc == -1:
        return "timeout"
    return "command exit %s" % rc if rc else "incomplete output"


def probe_tls(host, port, sni, groups=None, timeout=10):
    cmd = [OPENSSL, "s_client", "-connect", "%s:%d" % (host, port)]
    if sni and sni != "-":
        cmd += ["-servername", sni]
    if groups:
        cmd += ["-groups", groups]
    rc, out = checked_cmd(cmd, timeout, input_text="")
    result = parse_tls(out)
    result["rc"] = rc
    if rc == 0 and result["tls"] and result["group"]:
        if groups and result["group"] not in groups.split(":"):
            result["error"] = "unexpected forced group"
        return result
    refused = re.search(r"wrong version number|alert handshake failure|alert protocol version|no shared cipher|unexpected eof while reading|errno=(?:104|54)|packet length too long|record layer failure", out, re.I)
    if rc in (0, 1) and not result["tls"] and refused:
        return result
    result["error"] = measurement_error(rc)
    return result


def probe_ssh(host, port, forced=False, timeout=15):
    cmd = [SSH, "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "PreferredAuthentications=none",
           "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
           "-p", str(port)]
    if forced:
        cmd += ["-o", "KexAlgorithms=" + SSH_FORCED]
    cmd += ["-vv", "probe@" + host, "true"]
    rc, out = checked_cmd(cmd, timeout)
    kex = parse_ssh_kex(out)
    result = {"rc": rc, "kex": kex, "up": ssh_banner_seen(out)}
    # With authentication disabled, ssh normally exits 255 after key exchange.
    if kex and (rc == 0 or (rc == 255 and "Permission denied" in out)):
        if forced and kex != SSH_FORCED:
            result["error"] = "unexpected forced algorithm"
        return result
    if not kex and rc in (0, 255) and "no matching key exchange method found" in out:
        return result
    result["error"] = measurement_error(rc)
    return result


def judge_tls(expect, tcp, d, q):
    """(verdict, observed) for a TLS row. d = default-offer result, q = ML-KEM-only result."""
    if not tcp:
        return FAIL, "tcp closed"
    for label, probe in (("default", d), ("mlkem-only", q)):
        if probe.get("error"):
            return ERROR, label + ": " + probe["error"]
    dg = d["group"] if d["tls"] else None
    qg = q["group"] if q["tls"] else None
    obs = "default=%s mlkem-only=%s" % (dg or ("tls-no-group" if d["tls"] else "no-tls"),
                                       qg or ("tls-no-group" if q["tls"] else "refused"))
    if expect == "pq":
        return (PASS if dg == PQ_TLS and qg == PQ_TLS else FAIL), obs
    if expect == "classic-accepted":
        if is_pq_group(dg) or is_pq_group(qg):
            return FAIL, obs + " (now PQ-capable)"
        if not d["tls"]:
            return FAIL, obs + " (TLS gone)"
        return PASS, obs
    if expect == "plain":
        if d["tls"] or q["tls"]:
            return FAIL, obs + " (TLS appeared)"
        return PASS, obs
    return FAIL, "unknown expect " + expect


def judge_ssh(expect, d, f):
    """(verdict, observed) for an SSH row. d = default kex run, f = forced mlkem run."""
    for label, probe in (("default", d), ("forced", f)):
        if probe.get("error"):
            return ERROR, label + ": " + probe["error"]
    dk, fk = d["kex"], f["kex"]
    obs = "default=%s forced=%s" % (dk or ("no-kex" if d["up"] else "no-ssh"), fk or "refused")
    if expect == "ssh-pq":
        return (PASS if dk in PQ_SSH and fk == SSH_FORCED else FAIL), obs
    if expect == "ssh-classic-accepted":
        if dk in PQ_SSH or fk in PQ_SSH:
            return FAIL, obs + " (now PQ)"
        if not d["up"] or not dk:
            return FAIL, obs + " (ssh gone)"
        return PASS, obs
    return FAIL, "unknown expect " + expect


def probe_endpoint(row, tooling):
    base = {"name": row["name"], "hostport": "%s:%d" % (row["host"], row["port"]), "kind": row["kind"],
            "expect": row["expect"]}
    if row["kind"] == "tls" and not tooling["openssl"]:
        return dict(base, observed="openssl >= 3.5 missing (tooling)", verdict=ERROR)
    if row["kind"] == "ssh" and not tooling["ssh_mlkem"]:
        return dict(base, observed="local ssh lacks %s (tooling)" % SSH_FORCED, verdict=ERROR)
    tcp = tcp_open(row["host"], row["port"])
    if tcp is None:
        return dict(base, observed="tcp check failed", verdict=ERROR)
    if row["kind"] == "tls":
        if not tcp:
            v, o = judge_tls(row["expect"], False, None, None)
        else:
            d = probe_tls(row["host"], row["port"], row["sni"])
            q = probe_tls(row["host"], row["port"], row["sni"], groups=PQ_TLS)
            v, o = judge_tls(row["expect"], True, d, q)
    else:
        if not tcp:
            v, o = FAIL, "tcp closed"
        else:
            d = probe_ssh(row["host"], row["port"])
            f = probe_ssh(row["host"], row["port"], forced=True)
            v, o = judge_ssh(row["expect"], d, f)
    return dict(base, observed=o, verdict=v)


def check_tooling():
    rc, out = checked_cmd([OPENSSL, "version"], 5)
    ok = rc == 0 and openssl_ok(out)
    rc2, out2 = checked_cmd([SSH, "-Q", "kex"], 5)
    return {"openssl": ok, "openssl_text": out.strip().splitlines()[0] if out.strip() else "missing",
            "ssh_mlkem": rc2 == 0 and SSH_FORCED in out2.split()}


# ---------------------------------------------------------------- discovery

def parse_lb_services(kubectl_json):
    """kubectl `get svc -A -o json` text -> list of (ip, port, proto, 'ns/name')."""
    data = json.loads(kubectl_json)
    found = []
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("expected a service list")
    for it in data["items"]:
        spec = it.get("spec", {})
        if spec.get("type") != "LoadBalancer":
            continue
        meta = it.get("metadata", {})
        who = "%s/%s" % (meta.get("namespace", "?"), meta.get("name", "?"))
        for ing in (it.get("status", {}).get("loadBalancer", {}) or {}).get("ingress", []) or []:
            ip = ing.get("ip")
            if not ip:
                continue
            for p in spec.get("ports", []) or []:
                found.append((ip, int(p.get("port", 0)), p.get("protocol", "TCP"), who))
    return found


def is_covered(ip, port, rows):
    for r in rows:
        if r["host"] == ip and r["port"] == port:
            return True
    for r in rows:
        if r["host"] == ip and r["kind"] == "tls" and port in TLSISH_PORTS:
            return True
    return False


def discover(rows):
    """Return (list of UNCLASSIFIED result dicts, error text or None)."""
    rc, out = checked_cmd([KUBECTL, "get", "svc", "-A", "-o", "json"], 30, merge_stderr=False)
    if rc != 0:
        return [], "kubectl rc=%s" % rc
    try:
        svcs = parse_lb_services(out)
    except (ValueError, TypeError, AttributeError):
        return [], "kubectl output not parseable"
    seen, todo = set(), []
    for ip, port, proto, who in svcs:
        if (ip, port, proto) in seen or is_covered(ip, port, rows):
            continue
        seen.add((ip, port, proto))
        todo.append((ip, port, proto, who))
    return todo, None


def measure_unclassified(item):
    ip, port, proto, who = item
    base = {"name": "new:" + who, "hostport": "%s:%d" % (ip, port), "kind": "?", "expect": "unclassified",
            "verdict": UNCLASSIFIED}
    if proto != "TCP":
        return dict(base, observed="%s not probed" % proto)
    tcp = tcp_open(ip, port)
    if tcp is None:
        return dict(base, observed="tcp check failed", verdict=ERROR)
    if not tcp:
        return dict(base, observed="tcp closed")
    if port == 22:
        d = probe_ssh(ip, port)
        if d.get("error"):
            return dict(base, kind="ssh", observed=d["error"], verdict=ERROR)
        return dict(base, kind="ssh", observed="ssh kex=%s" % (d["kex"] or "none"))
    d = probe_tls(ip, port, "-")
    if d.get("error"):
        return dict(base, kind="tls", observed=d["error"], verdict=ERROR)
    if d["tls"]:
        return dict(base, kind="tls", observed="tls group=%s" % (d["group"] or "none"))
    return dict(base, kind="tcp", observed="tcp open, no tls")


# ---------------------------------------------------------------- cards

def alert_for(scope, state, summary, description, now_iso):
    labels = {"alertname": "PqcProbeRegression", "severity": "warning", "cause": "pqc-regression",
              "cause_scope": scope}
    canon = json.dumps(sorted(labels.items()))
    a = {"status": state, "labels": labels,
         "annotations": {"summary": summary, "description": description},
         "startsAt": now_iso, "endsAt": now_iso if state == "resolved" else "0001-01-01T00:00:00Z",
         "generatorURL": "", "fingerprint": hashlib.sha256(canon.encode()).hexdigest()[:16]}
    return a


def build_payload(alerts, status):
    return {"version": "4", "groupKey": "pqc-probe:pqc-regression", "status": status, "receiver": "pqc-probe",
            "groupLabels": {"cause": "pqc-regression"},
            "commonLabels": {"alertname": "PqcProbeRegression", "severity": "warning", "cause": "pqc-regression"},
            "commonAnnotations": {}, "externalURL": "", "alerts": alerts}


def clean_text(s):
    """Plain English only: no em dash, en dash or double hyphen in anything that leaves the box."""
    return str(s).replace("\u2014", ",").replace("\u2013", "-").replace("--", "-")


def regression_alert(res, now_iso):
    return alert_for(res["name"], "firing",
                     clean_text("PQ regression on %s" % res["name"]),
                     clean_text("%s at %s (%s) expected %s but the weekly probe saw: %s." %
                                (res["name"], res["hostport"], res["kind"], res["expect"], res["observed"])),
                     now_iso)


def resolved_alert(scope, now_iso):
    return alert_for(scope, "resolved", clean_text("PQ probe passes again for %s" % scope),
                     clean_text("%s passed the weekly PQ probe again." % scope), now_iso)


def post_card(payload, url, token_file):
    """POST the payload with curl; the token goes in via a stdin curl config, never argv, never printed.
    Returns (ok, short reason)."""
    try:
        with open(os.path.expanduser(token_file), encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        return False, "token file unreadable"
    if not token or "\n" in token or "\r" in token:
        return False, "token file invalid"
    cfg = ('url = "%s"\nrequest = "POST"\nheader = "Content-Type: application/json"\n'
           'header = "Authorization: Bearer %s"\ndata-binary = "@-"\n' % (url, token.replace("\\", "\\\\").replace('"', '\\"')))
    # curl reads the config from stdin, so the body cannot also be stdin: write it to a private temp file.
    fd, tmp = tempfile.mkstemp(prefix="pqc-probe-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.chmod(tmp, 0o600)
        cfg = cfg.replace('data-binary = "@-"', 'data-binary = "@%s"' % tmp)
        rc, out = checked_cmd([CURL, "-sS", "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10"],
                          15, input_text=cfg)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    code = out.strip() if re.fullmatch(r"[0-9]{3}", out.strip()) else "unknown"
    if rc == 0 and code == "200":
        return True, "http 200"
    reason = "curl exit %s" % rc if rc != 0 else "http %s" % code
    return False, reason


def load_state(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return {"failing": {}}
    if (not isinstance(d, dict) or not isinstance(d.get("failing"), dict)
            or any(not isinstance(entry, dict) for entry in d["failing"].values())):
        raise ValueError("invalid card state")
    return d


def save_state(path, state):
    p = os.path.expanduser(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


# ---------------------------------------------------------------- tailnet (tailscaled metrics)

def tailscale_bin():
    for c in TAILSCALE_CANDIDATES:
        if os.access(c, os.X_OK):
            return c
    return None


def parse_wg_counters(text):
    """Counter name -> int for the four WireGuard handshake counters in `tailscale debug metrics` output. A counter
    that is duplicated, negative or not an integer is left out (ambiguous, so not measurable)."""
    want = set(WG_HYBRID + WG_CLASSIC)
    found, bad = {}, set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in want:
            try:
                v = int(parts[1])
            except ValueError:
                v = -1
            if parts[0] in found or parts[0] in bad or v < 0:
                bad.add(parts[0])
                found.pop(parts[0], None)
            else:
                found[parts[0]] = v
    return found


def hybrid_capable(version):
    m = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:-[A-Za-z0-9.-]+)?", version)
    return bool(m and tuple(map(int, m.groups())) >= (1, 106, 4))


def tailnet_json(cmd):
    rc, out = checked_cmd(cmd, 15, merge_stderr=False)
    if rc == 0:
        try:
            data = json.loads(out)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {}


def old_peers(exe):
    """(first DNS label, version) for old or unreadable peers. None means no reliable list."""
    peers = tailnet_json([exe, "status", "--json"]).get("Peer")
    if not isinstance(peers, dict):
        return None
    old = []
    for peer in peers.values():
        ips = peer.get("TailscaleIPs") if isinstance(peer, dict) else None
        if not isinstance(ips, list) or not ips or not isinstance(ips[0], str) or not ips[0]:
            return None
        node = tailnet_json([exe, "whois", "--json", ips[0]]).get("Node")
        if not isinstance(node, dict):
            node = {}
        name = node.get("Name") or peer.get("DNSName") or peer.get("HostName")
        name = name.split(".")[0] if isinstance(name, str) else ""
        host = node.get("Hostinfo")
        version = host.get("IPNVersion") if isinstance(host, dict) else None
        if not isinstance(version, str) or not version:
            version = "unreadable"
        if not hybrid_capable(version):
            name = name or "?" + ips[0]
            # Only unchanged labels can match parse_allow_classic, which forbids '?'.
            if len(name) > 63:
                name = name[:62] + "?"
            old.append((re.sub(r"[^A-Za-z0-9._+-]", "?", name),
                        re.sub(r"[^A-Za-z0-9._+-]", "?", version[:40])))
    return sorted(old)


def parse_allow_classic(spec):
    """'NAME@YYYY-MM-DD' -> (name, date). Raises ValueError on anything else (so a typo never silently widens)."""
    name, sep, d = (spec or "").partition("@")
    if not sep or not re.fullmatch(r"[A-Za-z0-9._-]+", name) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d, re.ASCII):
        raise ValueError("expected NAME@YYYY-MM-DD")
    return name, datetime.date.fromisoformat(d)


CUMULATIVE = object()  # judge_tailnet(prev=CUMULATIVE): judge the counters since tailscaled started (no baseline kept)
WG_ALL = WG_HYBRID + WG_CLASSIC


STAMP = "%Y-%m-%dT%H:%M:%SZ"


def tailscaled_start():
    """"<start time, UTC, STAMP> pid <n>" of the one running tailscaled (ps has whole seconds only), or None when that cannot be established. Its own
    tailscaled children (same name) are not counted; two independent daemons are ambiguous."""
    rc, out = checked_cmd(["/usr/bin/env", "LC_ALL=C", "TZ=UTC", "/bin/ps", "-axo", "pid=,ppid=,lstart=,comm="], 15,
                          merge_stderr=False)
    if rc != 0:
        return None
    procs = {}
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) == 8 and os.path.basename(parts[7].strip()) == "tailscaled":
            procs[parts[0]] = (parts[1], " ".join(parts[2:7]), parts[0])
    roots = [(started, pid) for ppid, started, pid in procs.values() if ppid not in procs]
    if len(roots) != 1:
        return None
    try:
        started, pid = roots[0]
        return "%s pid %s" % (datetime.datetime.strptime(started, "%a %b %d %H:%M:%S %Y").strftime(STAMP), pid)
    except ValueError:
        return None


def restarted_since(prev, start):
    """True when the process that wrote the baseline is not the one running now. A baseline from before the start
    time was stored has only its own timestamp: a process started in that second or later is a restart. With neither
    readable the process cannot be told apart, so that is a restart too."""
    if prev.get("proc_start"):
        return start != prev["proc_start"]
    try:
        at = datetime.datetime.strptime(prev.get("at") or "", STAMP)
    except ValueError:
        return True
    return start.split()[0] >= at.strftime(STAMP)


def judge_tailnet(rc, text, allow=None, today=None, prev=CUMULATIVE, restarted=False, old=None):
    """(verdict, observed). Hybrid only when every counter is present, no classic handshake was counted and at least
    one hybrid one was. A stopped tailscaled, a missing counter or no handshake yet is never a pass.

    prev is the counter dict stored by the previous run, or None on the first run (no baseline). The counters count
    since tailscaled started, so an old classic handshake would stay forever: with a baseline the verdict is on the
    increase since then. restarted (the start time changed) or a counter below its stored value means there is no
    increase to judge: new classic handshakes since the restart are still FAIL, anything else is RESTART, never PASS
    (the old process's handshakes are lost, and the new counters may have caught up with the stored ones). This run's
    counters become the new baseline. The first run has no baseline, so nothing to compare with: always ERROR (classic
    handshakes of before cannot be dated or seen), never a pass."""
    if rc != 0:
        return ERROR, "not measurable: tailscale debug metrics failed (rc=%s)" % rc
    c = parse_wg_counters(text)
    missing = [n for n in WG_ALL if n not in c]
    if missing:
        return ERROR, "not measurable: %d of 4 handshake counters missing or unreadable" % len(missing)
    note = ""
    if prev is CUMULATIVE:
        d = dict(c)
    elif prev is None:
        return ERROR, ("not measurable: first run, no baseline (since tailscaled start: hybrid=%d classic=%d), "
                       "baseline stored, next run judges the increase" % (
                           sum(c[n] for n in WG_HYBRID), sum(c[n] for n in WG_CLASSIC)))
    elif restarted or any(c[n] < prev.get(n, 0) for n in WG_ALL):
        restarted = True
        d = dict(c)
        note = " (tailscaled restarted since the last run, counted since the restart)"
    else:
        d = {n: c[n] - prev.get(n, 0) for n in WG_ALL}
        note = " (increase since the last run)"
    hyb = sum(d[n] for n in WG_HYBRID)
    cla = sum(d[n] for n in WG_CLASSIC)
    counts = "hybrid=%d classic=%d" % (hyb, cla)
    if cla > 0:
        failure = "classic: %s%s" % (counts, note)
        if not allow or not hyb or (today or datetime.date.today()) > allow[1]:
            return FAIL, failure
        if old is None:
            return FAIL, failure + " (peer list unreadable)"
        if any(name != allow[0] for name, version in old):
            return FAIL, failure + " (old or unreadable peer outside exception for %s)" % allow[0]
        note += " (classic tolerated for %s until %s, counters cannot name the peer)" % (allow[0], allow[1].isoformat())
    if restarted and prev is not CUMULATIVE:
        return RESTART, "no increase to judge: %s%s, new baseline stored, next run judges the increase" % (counts, note)
    if hyb > 0:
        return PASS, "hybrid: %s%s" % (counts, note)
    return ERROR, "not measurable: no handshake counted %s (%s)" % (
        "yet" if prev is CUMULATIVE else "since the last run", counts)


def probe_tailnet(allow=None, prev=CUMULATIVE, canary=None):
    base = {"name": "tailnet-wireguard", "hostport": "tailscaled", "kind": "tailnet", "expect": "hybrid"}
    exe = tailscale_bin()
    if exe is None:
        return dict(base, observed="not measurable: tailscale binary not found", verdict=ERROR)
    # Read the start time on both sides of the counters, so both belong to the same process.
    start = tailscaled_start()
    ping = ""
    if canary:
        rc, _ = checked_cmd([exe, "ping", "--tsmp", "-c", "1", "--timeout", "10s", canary], 15)
        if rc:
            ping = " (canary ping to %s failed, rc=%s)" % (canary, rc)
    rc, out = checked_cmd([exe, "debug", "metrics"], 15)
    if start is None or tailscaled_start() != start:
        return dict(base, observed="not measurable: tailscaled start time unreadable or changed during the "
                                   "measurement, baseline kept" + ping, verdict=ERROR)
    restarted = isinstance(prev, dict) and restarted_since(prev, start)
    old = old_peers(exe)
    v, o = judge_tailnet(rc, out, allow, prev=prev, restarted=restarted, old=old)
    if old:
        o += " (old or unreadable peers: %s)" % ", ".join("%s %s" % pair for pair in old)
    elif old is None and "peer list unreadable" not in o:
        o += " (peer list unreadable)"
    r = dict(base, observed=o + ping, verdict=v)
    if rc == 0:
        c = parse_wg_counters(out)
        if all(n in c for n in WG_ALL):
            r["counters"] = {n: c[n] for n in WG_ALL}
            r["proc_start"] = start
    return r


def tailnet_baseline(state):
    """Stored counters from a loaded state dict, plus "at" and "proc_start" when stored as text; None when the counters
    are absent or malformed (then: first run)."""
    t = (state or {}).get("tailnet")
    c = t.get("counters") if isinstance(t, dict) else None
    if (isinstance(c, dict) and all(isinstance(c.get(n), int) and not isinstance(c.get(n), bool) and c[n] >= 0
                                    for n in WG_ALL)):
        marks = {k: t[k] for k in ("at", "proc_start") if isinstance(t.get(k), str)}
        return dict({n: c[n] for n in WG_ALL}, **marks)
    return None


# ---------------------------------------------------------------- output

def format_table(results):
    cols = ("name", "hostport", "kind", "expect", "verdict", "observed")
    heads = ("NAME", "HOST:PORT", "KIND", "EXPECT", "VERDICT", "OBSERVED")
    w = [max(len(h), *(len(str(r[c])) for r in results)) if results else len(h) for c, h in zip(cols, heads)]
    lines = ["  ".join(h.ljust(n) for h, n in zip(heads, w)).rstrip()]
    for r in results:
        lines.append("  ".join(str(r[c]).ljust(n) for c, n in zip(cols, w)).rstrip())
    return "\n".join(lines)


def evidence_text(results, stamp, overall, notes):
    lines = ["# pqc-probe evidence %s overall=%s" % (stamp, overall)]
    lines += ["# note: " + clean_text(n) for n in notes]
    lines.append("# name\thost:port\tkind\texpect\tobserved\tverdict")
    for r in results:
        lines.append("\t".join([r["name"], r["hostport"], r["kind"], r["expect"], r["observed"], r["verdict"]]))
    return "\n".join(lines) + "\n"


def write_evidence(dirpath, stamp, text):
    os.makedirs(dirpath, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dirpath) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
        os.fchmod(f.fileno(), 0o644)
        n = 1
        while True:
            name = "%s%s.txt" % (stamp, "" if n == 1 else "-%d" % n)
            path = os.path.join(dirpath, name)
            try:
                os.link(f.name, path)
                return path
            except FileExistsError:
                n += 1


def quiet_hours(now_local):
    return now_local.hour >= 23 or now_local.hour < 7


# ---------------------------------------------------------------- main flow

def run_probe(rows, discovery=True, tailnet=False, tailnet_allow=None, tailnet_prev=CUMULATIVE, tailnet_canary=None):
    """Returns dict: verdict (PASS/DEVIATION/BLIND), results, deviations [(scope, text, cardable)], notes."""
    passed = set()
    out = {"passed": passed, "results": [], "deviations": [], "notes": [], "blind": False}
    if not tcp_open(*CONTROL):
        out["blind"] = True
        out["deviations"].append(("control", "probe blind: control port %s:%d is closed" % CONTROL, False))
        return out
    tooling = check_tooling()
    out["notes"].append("tooling: " + tooling["openssl_text"])
    if tooling["openssl"]:
        passed.add("tooling-openssl")
    else:
        out["deviations"].append(("tooling-openssl", "openssl 3.5 or newer missing at %s" % OPENSSL, True))
    if tooling["ssh_mlkem"]:
        passed.add("tooling-ssh")
    elif any(r["kind"] == "ssh" for r in rows):
        out["deviations"].append(("tooling-ssh", "local ssh lacks %s" % SSH_FORCED, True))
    unclassified = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_THREADS) as ex:
        futs = [ex.submit(contextvars.copy_context().run, probe_endpoint, r, tooling) for r in rows]
        disc_todo = None
        if discovery:
            disc_todo, err = discover(rows)
            if err:
                out["deviations"].append(("discovery", "discovery unavailable (%s)" % err, True))
                out["notes"].append("discovery unavailable")
            else:
                passed.add("discovery")
                unclassified = [ex.submit(contextvars.copy_context().run, measure_unclassified, it) for it in disc_todo]
        else:
            out["notes"].append("discovery skipped by option")
        out["results"] = [f.result() for f in futs]
        out["results"] += [f.result() for f in unclassified]
    if tailnet:
        out["results"].append(probe_tailnet(tailnet_allow, tailnet_prev, tailnet_canary))
    for r in out["results"]:
        if r["verdict"] == PASS:
            passed.add(r["name"])
        elif r["verdict"] in (FAIL, ERROR, RESTART) and not r["observed"].endswith("(tooling)"):
            out["deviations"].append((r["name"], "%s %s: %s" % (r["name"], r["hostport"], r["observed"]),
                                      r["expect"] != "unclassified"))
    return out


def send_push(summary, log):
    if not os.path.exists(PKA_ALERT):
        log("push skipped: %s not found" % PKA_ALERT)
        return
    rc, _ = checked_cmd([PKA_ALERT, "--info", "pqc-probe", "PQ probe deviation", clean_text(summary)[:300]], 30)
    log("push sent (info, no sound) rc=%s" % rc)


def main(argv=None, now_utc=None, now_local=None):
    ap = argparse.ArgumentParser(description="Weekly PQ probe")
    ap.add_argument("--endpoints", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "endpoints.tsv"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-discovery", action="store_true")
    ap.add_argument("--card-url", default=DEFAULT_CARD_URL)
    ap.add_argument("--token-file", default=DEFAULT_TOKEN_FILE)
    ap.add_argument("--evidence-dir", default=None)
    ap.add_argument("--state-file", default=DEFAULT_STATE)
    ap.add_argument("--tailnet", action="store_true", help="also check the tailnet WireGuard handshakes (hybrid or classic)")
    ap.add_argument("--tailnet-canary", metavar="NAME", help="ping a hybrid peer before reading the counters")
    ap.add_argument("--tailnet-allow-classic", metavar="NAME@YYYY-MM-DD", default=None,
                    help="tolerate classic handshakes (while hybrid ones exist) for one named old client until that date")
    ap.add_argument("--no-push", action="store_true", help="never call pka-alert (tests)")
    a = ap.parse_args(argv)

    clock = datetime.datetime.now
    if now_local is not None:
        start = time.monotonic()
        clock = lambda: now_local + datetime.timedelta(seconds=time.monotonic() - start)
    token = _local_clock.set(None if a.force else clock)
    try:
        seconds_available()
        return execute(a, now_utc or datetime.datetime.utcnow())
    except QuietHours:
        print("pqc-probe: refusing to run between 23:00 and 07:00 (AGR-074). Force option required to override")
        return 3
    finally:
        _local_clock.reset(token)


def execute(a, now_utc):
    try:
        rows = load_endpoints(a.endpoints)
    except (OSError, ValueError) as e:
        print("pqc-probe: endpoints file error: %s" % e)
        return 2

    allow = None
    if a.tailnet_allow_classic is not None:
        try:
            allow = parse_allow_classic(a.tailnet_allow_classic)
        except ValueError as e:
            print("pqc-probe: bad --tailnet-allow-classic: %s" % e)
            return 2

    def log(s):
        print("pqc-probe: " + s)

    def with_tailnet(st):
        # Keep the baseline moving only with a fully measured counter set; otherwise keep the old one.
        if counters:
            st["tailnet"] = {"counters": counters, "at": now_utc.strftime(STAMP), "proc_start": proc_start}
        elif tailnet_old:
            st["tailnet"] = tailnet_old
        return st

    prev, tailnet_old = CUMULATIVE, None
    if a.tailnet:
        try:
            st0 = load_state(a.state_file)
            prev, tailnet_old = tailnet_baseline(st0), st0.get("tailnet")
        except (OSError, ValueError):
            prev = None
    res = run_probe(rows, discovery=not a.no_discovery, tailnet=a.tailnet, tailnet_allow=allow,
                    tailnet_prev=prev, tailnet_canary=a.tailnet_canary)
    tn = next((r for r in res["results"] if r.get("kind") == "tailnet"), {})
    counters, proc_start = tn.get("counters"), tn.get("proc_start")
    stamp = now_utc.strftime("%Y%m%dT%H%MZ")
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    devs = res["deviations"]
    extra = []
    state = None
    if not a.dry_run and not res["blind"]:
        try:
            state = load_state(a.state_file)
        except (OSError, ValueError) as err:
            extra.append("card state load failed: %s" % type(err).__name__)
    if state is not None:
        prev = set(state["failing"])
        cardable = {d[0]: d[1] for d in devs if d[2]}
        firing = []
        by_name = {r["name"]: r for r in res["results"]}
        for scope, text in sorted(cardable.items()):
            r = by_name.get(scope) or {"name": scope, "hostport": "-", "kind": "-", "expect": "-", "observed": text}
            firing.append(regression_alert(r, now_iso))
        new_state = state["failing"].copy()
        if firing:
            ok, why = post_card(build_payload(firing, "firing"), a.card_url, a.token_file)
            log("card firing post (%d alert%s): %s" % (len(firing), "" if len(firing) == 1 else "s", why))
            if not ok:
                extra.append("card endpoint failed: %s" % why)
            for s in cardable:
                new_state[s] = {"since": state["failing"].get(s, {}).get("since", now_iso)}
        recovered = sorted((prev & res["passed"]) - set(cardable))
        if recovered and firing:
            # Keep newly fired scopes if quiet hours interrupt resolution.
            save_state(a.state_file, with_tailnet({"failing": new_state, "updated": now_iso}))
        if recovered:
            ok, why = post_card(build_payload([resolved_alert(s, now_iso) for s in recovered], "resolved"),
                                a.card_url, a.token_file)
            log("card resolved post (%d): %s" % (len(recovered), why))
            if not ok:
                extra.append("card endpoint failed: %s" % why)
            else:
                for s in recovered:
                    del new_state[s]
        save_state(a.state_file, with_tailnet({"failing": new_state, "updated": now_iso}))
    if extra:
        devs = devs + [("card", e, False) for e in extra]
    overall = BLIND if res["blind"] else ("DEVIATION" if devs else PASS)

    if res["blind"]:
        print("VERDICT BLIND: %s" % devs[0][1])
    else:
        print(format_table(res["results"]))
        print("\nVERDICT %s (%d deviation%s, %d unclassified)" % (
            overall, len(devs), "" if len(devs) == 1 else "s",
            sum(1 for r in res["results"] if r["verdict"] == UNCLASSIFIED)))
        for d in devs:
            print("  deviation: " + d[1])

    ev_dir = a.evidence_dir
    if ev_dir is None and not a.dry_run:
        ev_dir = os.path.join(REPO_ROOT, EVIDENCE_REL)
    if ev_dir:
        notes = list(res["notes"]) + ["deviation: " + d[1] for d in devs]
        path = write_evidence(ev_dir, stamp, evidence_text(res["results"], stamp, overall, notes))
        log("evidence written: %s" % path)

    if devs and not a.dry_run and not a.no_push:
        send_push("; ".join(d[1] for d in devs), log)
    return 1 if devs else 0


if __name__ == "__main__":
    sys.exit(main())
