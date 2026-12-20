#!/usr/bin/python3
"""Weekly post-quantum (PQ) probe for the home network (chg-2026-12-03-004 item 6).

Run as: /usr/bin/python3 -I hack/pqc-probe/pqc_probe.py   (stdlib only, Python 3.9 compatible)

It measures, from the Mini, whether each endpoint in endpoints.tsv still negotiates a post-quantum hybrid key exchange
(TLS group X25519MLKEM768, SSH kex mlkem768x25519-sha256 or sntrup761x25519-sha512), compares against what the row
expects, writes write-once evidence, and on a deviation opens a card (Alertmanager v4 webhook to alert-cards) and sends
one low-priority team push. LAN probing shells out to openssl, nc and ssh (macOS local-network privacy allows those
binaries, not Python sockets). See README.md.

Exit codes: 0 all pass, 1 any deviation, 3 refused (quiet hours 23:00 to 07:00 local, unless --force), 2 usage error.
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys

OPENSSL = "/opt/homebrew/bin/openssl"
SSH = "/usr/bin/ssh"
NC = "/usr/bin/nc"
CURL = "/usr/bin/curl"
KUBECTL = os.path.expanduser("~/.local/share/mise/shims/kubectl")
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

PASS, FAIL, UNCLASSIFIED, BLIND = "PASS", "FAIL", "UNCLASSIFIED", "BLIND"


# ---------------------------------------------------------------- process helper (patched in tests)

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
    proto = re.search(r"^\s*Protocol\s*:\s*(\S+)", text, re.M)
    cipher_none = re.search(r"Cipher is \(NONE\)|^\s*Cipher\s*:\s*(0000|\(NONE\))\s*$", text, re.M)
    tls = bool(proto) and not cipher_none
    group = None
    m = re.search(r"Negotiated TLS1\.3 group:\s*(\S+)", text)
    if m:
        group = m.group(1)
    else:
        m = re.search(r"(?:Peer|Server) Temp Key:\s*([A-Za-z0-9_\-]+)", text)
        if m:
            group = m.group(1)
    return {"tls": tls, "group": group if tls else None}


def parse_ssh_kex(text):
    """Parse `ssh -vv` text -> negotiated kex algorithm, or None."""
    m = re.search(r"kex: algorithm:\s*([^\s(]\S*)", text)  # "(no match)" on a failed negotiation is not a kex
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
    names = [r["name"] for r in rows]
    if len(set(names)) != len(names):
        raise ValueError("duplicate endpoint names in %s" % path)
    return rows


# ---------------------------------------------------------------- probes

def tcp_open(host, port, timeout=3):
    rc, _ = run_cmd([NC, "-z", "-G", str(timeout), "-w", str(timeout), host, str(port)], timeout + 3)
    return rc == 0


def probe_tls(host, port, sni, groups=None, timeout=10):
    cmd = [OPENSSL, "s_client", "-connect", "%s:%d" % (host, port)]
    if sni and sni != "-":
        cmd += ["-servername", sni]
    if groups:
        cmd += ["-groups", groups]
    rc, out = run_cmd(cmd, timeout, input_text="")
    return parse_tls(out)


def probe_ssh(host, port, forced=False, timeout=15):
    cmd = [SSH, "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "PreferredAuthentications=none",
           "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
           "-p", str(port)]
    if forced:
        cmd += ["-o", "KexAlgorithms=" + SSH_FORCED]
    cmd += ["-vv", "probe@" + host, "true"]
    rc, out = run_cmd(cmd, timeout)
    return {"kex": parse_ssh_kex(out), "up": ssh_banner_seen(out)}


def judge_tls(expect, tcp, d, q):
    """(verdict, observed) for a TLS row. d = default-offer result, q = ML-KEM-only result."""
    if not tcp:
        return FAIL, "tcp closed"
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
    dk, fk = d["kex"], f["kex"]
    obs = "default=%s forced=%s" % (dk or ("no-kex" if d["up"] else "no-ssh"), fk or "refused")
    if expect == "ssh-pq":
        return (PASS if dk in PQ_SSH and fk == SSH_FORCED else FAIL), obs
    if expect == "ssh-classic-accepted":
        if dk in PQ_SSH or fk in PQ_SSH:
            return FAIL, obs + " (now PQ)"
        if not d["up"]:
            return FAIL, obs + " (ssh gone)"
        return PASS, obs
    return FAIL, "unknown expect " + expect


def probe_endpoint(row, tooling):
    base = {"name": row["name"], "hostport": "%s:%d" % (row["host"], row["port"]), "kind": row["kind"],
            "expect": row["expect"]}
    if row["kind"] == "tls" and not tooling["openssl"]:
        return dict(base, observed="openssl >= 3.5 missing (tooling)", verdict=FAIL)
    if row["kind"] == "ssh" and not tooling["ssh_mlkem"]:
        return dict(base, observed="local ssh lacks %s (tooling)" % SSH_FORCED, verdict=FAIL)
    tcp = tcp_open(row["host"], row["port"])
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
    rc, out = run_cmd([OPENSSL, "version"], 5)
    ok = rc == 0 and openssl_ok(out)
    rc2, out2 = run_cmd([SSH, "-Q", "kex"], 5)
    return {"openssl": ok, "openssl_text": out.strip().splitlines()[0] if out.strip() else "missing",
            "ssh_mlkem": rc2 == 0 and SSH_FORCED in out2.split()}


# ---------------------------------------------------------------- discovery

def parse_lb_services(kubectl_json):
    """kubectl `get svc -A -o json` text -> list of (ip, port, proto, 'ns/name')."""
    data = json.loads(kubectl_json)
    found = []
    for it in data.get("items", []):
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
    rc, out = run_cmd([KUBECTL, "get", "svc", "-A", "-o", "json"], 30, merge_stderr=False)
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
    if not tcp_open(ip, port):
        return dict(base, observed="tcp closed")
    if port == 22:
        d = probe_ssh(ip, port)
        return dict(base, kind="ssh", observed="ssh kex=%s" % (d["kex"] or "none"))
    d = probe_tls(ip, port, "-")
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
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix="pqc-probe-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.chmod(tmp, 0o600)
        cfg = cfg.replace('data-binary = "@-"', 'data-binary = "@%s"' % tmp)
        rc, out = run_cmd([CURL, "-sS", "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10"],
                          15, input_text=cfg)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    code = out.strip()[-3:]
    if rc == 0 and code == "200":
        return True, "http 200"
    reason = "curl exit %s" % rc if rc != 0 else "http %s" % code
    return False, reason


def load_state(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("failing"), dict) else {"failing": {}}
    except (OSError, ValueError):
        return {"failing": {}}


def save_state(path, state):
    p = os.path.expanduser(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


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
    n = 0
    while True:
        name = "%s%s.txt" % (stamp, "" if n == 0 else "-%d" % (n + 1))
        try:
            fd = os.open(os.path.join(dirpath, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            break
        except FileExistsError:
            n += 1
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return os.path.join(dirpath, name)


def quiet_hours(now_local):
    return now_local.hour >= 23 or now_local.hour < 7


# ---------------------------------------------------------------- main flow

def run_probe(rows, discovery=True):
    """Returns dict: verdict (PASS/DEVIATION/BLIND), results, deviations [(scope, text, cardable)], notes."""
    out = {"results": [], "deviations": [], "notes": [], "blind": False}
    if not tcp_open(*CONTROL):
        out["blind"] = True
        out["deviations"].append(("control", "probe blind: control port %s:%d is closed" % CONTROL, False))
        return out
    tooling = check_tooling()
    out["notes"].append("tooling: " + tooling["openssl_text"])
    if not tooling["openssl"]:
        out["deviations"].append(("tooling-openssl", "openssl 3.5 or newer missing at %s" % OPENSSL, True))
    if not tooling["ssh_mlkem"] and any(r["kind"] == "ssh" for r in rows):
        out["deviations"].append(("tooling-ssh", "local ssh lacks %s" % SSH_FORCED, True))
    unclassified = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_THREADS) as ex:
        futs = [ex.submit(probe_endpoint, r, tooling) for r in rows]
        disc_todo = None
        if discovery:
            disc_todo, err = discover(rows)
            if err:
                out["deviations"].append(("discovery", "discovery unavailable (%s)" % err, True))
                out["notes"].append("discovery unavailable")
            else:
                unclassified = [ex.submit(measure_unclassified, it) for it in disc_todo]
        else:
            out["notes"].append("discovery skipped by option")
        out["results"] = [f.result() for f in futs]
        out["results"] += [f.result() for f in unclassified]
    tooling_scopes = {d[0] for d in out["deviations"]}
    for r in out["results"]:
        if r["verdict"] == FAIL and not r["observed"].endswith("(tooling)"):
            out["deviations"].append((r["name"], "%s %s: %s" % (r["name"], r["hostport"], r["observed"]), True))
    return out


def send_push(summary, log):
    if not os.path.exists(PKA_ALERT):
        log("push skipped: %s not found" % PKA_ALERT)
        return
    rc, _ = run_cmd([PKA_ALERT, "--info", "pqc-probe", "PQ probe deviation", clean_text(summary)[:300]], 30)
    log("push sent (--info, no sound) rc=%s" % rc)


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
    ap.add_argument("--no-push", action="store_true", help="never call pka-alert (tests)")
    a = ap.parse_args(argv)

    now_local = now_local or datetime.datetime.now()
    now_utc = now_utc or datetime.datetime.utcnow()
    if quiet_hours(now_local) and not a.force:
        print("pqc-probe: refusing to run between 23:00 and 07:00 (AGR-074); use --force to override")
        return 3
    try:
        rows = load_endpoints(a.endpoints)
    except (OSError, ValueError) as e:
        print("pqc-probe: endpoints file error: %s" % e)
        return 2

    def log(s):
        print("pqc-probe: " + s)

    res = run_probe(rows, discovery=not a.no_discovery)
    stamp = now_utc.strftime("%Y%m%dT%H%MZ")
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    devs = res["deviations"]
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

    if a.dry_run:
        return 1 if devs else 0

    # card handling (not on BLIND: one notice only, state untouched)
    extra = []
    if not res["blind"]:
        state = load_state(a.state_file)
        prev = set(state["failing"])
        cardable = {d[0]: d[1] for d in devs if d[2]}
        firing = []
        by_name = {r["name"]: r for r in res["results"]}
        for scope, text in sorted(cardable.items()):
            r = by_name.get(scope) or {"name": scope, "hostport": "-", "kind": "-", "expect": "-", "observed": text}
            firing.append(regression_alert(r, now_iso))
        new_state = {}
        if firing:
            ok, why = post_card(build_payload(firing, "firing"), a.card_url, a.token_file)
            log("card firing post (%d alert%s): %s" % (len(firing), "" if len(firing) == 1 else "s", why))
            if not ok:
                extra.append("card endpoint failed: %s" % why)
            for s in cardable:
                new_state[s] = {"since": state["failing"].get(s, {}).get("since", now_iso)}
        recovered = sorted(prev - set(cardable))
        if recovered:
            ok, why = post_card(build_payload([resolved_alert(s, now_iso) for s in recovered], "resolved"),
                                a.card_url, a.token_file)
            log("card resolved post (%d): %s" % (len(recovered), why))
            if not ok:
                extra.append("card endpoint failed: %s" % why)
                for s in recovered:
                    new_state[s] = state["failing"][s]
        save_state(a.state_file, {"failing": new_state, "updated": now_iso})
    if extra:
        devs = devs + [("card", e, False) for e in extra]
        print("  deviation: " + "; ".join(extra))
    if devs and not a.no_push:
        send_push("; ".join(d[1] for d in devs), log)
    return 1 if devs else 0


if __name__ == "__main__":
    sys.exit(main())
