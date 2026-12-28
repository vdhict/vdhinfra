#!/usr/bin/env python3
"""Argus — daily security posture scan (weekly until chg-2026-10-28-002).

Read-only checks across the cluster + repo. Findings are recorded as
events on a single posture-scan change record. High-severity findings
also open an incident so they can't be ignored: one open incident per
stable finding id; a finding seen again adds at most one `investigated`
event a day; reviewed known findings in hack/ops/posture-baseline.json
open none (wq-341).

F5 (Argus wq-140 G6, chg-2026-11-13-002): the record is FIXED-FIELD ONLY (check name, severity, counts, a 12-hex
finding id). Titles, targets, evidence and exception text stay in the pod log (Loki, local). ops/ops exempts exactly
that shape from its client/family term fence, so no term list ever has to live in the cluster (AGR-073).

Runs from /scripts inside cluster-health pod context. Clones the repo
to read ops/, gitleaks-scans the working tree, and queries kubectl for
RBAC + Services + Certificates.

Best-effort: any individual probe failing is logged but doesn't fail
the whole scan. The goal is a usable report, not a perfect one.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import datetime as dt
import hashlib
import http.client
import ipaddress
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, "/scripts")
from git_push import mint_installation_token  # noqa: E402
from lib import log, prom_query, today  # noqa: E402
import forge_inventory  # noqa: E402


def load_accepted_risks(workdir: Path) -> list[dict]:
    """Read ops/accepted_risks.yaml from the cloned repo. Returns the list
    of risks, or [] if the file is absent or unparseable. Used by
    apply_accepted_risks() to downgrade matching findings."""
    p = workdir / "ops" / "accepted_risks.yaml"
    if not p.exists():
        return []
    # Tiny YAML parser is fine — schema is flat.
    try:
        import yaml  # type: ignore
        with p.open() as f:
            data = yaml.safe_load(f) or {}
        return data.get("risks") or []
    except ImportError:
        # Fall back: parse by hand. Schema is intentionally simple — but
        # we MUST strip surrounding quotes from values, otherwise the
        # regex includes literal `"` characters and never matches.
        risks: list[dict] = []
        cur: dict | None = None
        def _unquote(s: str) -> str:
            s = s.strip()
            if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
                return s[1:-1]
            return s
        for raw in p.read_text().splitlines():
            line = raw.rstrip()
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith("  - id:"):
                if cur:
                    risks.append(cur)
                cur = {"id": _unquote(line.split("id:", 1)[1])}
                continue
            if cur is None or not line.startswith("    "):
                continue
            k, _, v = line.strip().partition(":")
            cur[k.strip()] = _unquote(v)
        if cur:
            risks.append(cur)
        return risks


def apply_accepted_risks(findings: list[dict], risks: list[dict]) -> list[dict]:
    """For each finding that matches an accepted-risk entry (both
    finding_title AND target patterns), downgrade severity to `info` and
    attach an `accepted_risk` pointer. Returns the modified list (in place)."""
    if not risks:
        return findings
    compiled = []
    for r in risks:
        try:
            t = re.compile(r.get("finding_title", "") or ".*")
            g = re.compile(r.get("target", "") or ".*")
        except re.error as e:
            log(f"argus: bad regex in accepted_risk {r.get('id','?')}: {e}")
            continue
        compiled.append((r, t, g))
    for f in findings:
        for r, t_re, g_re in compiled:
            if t_re.search(f.get("title", "")) and g_re.search(f.get("target", "")):
                f["original_severity"] = f.get("severity")
                f["severity"] = "info"
                f["accepted_risk"] = r.get("id")
                f["accepted_risk_adr"] = r.get("adr")
                break
    return findings

GIT_REMOTE = os.environ.get("GIT_REMOTE", "https://github.com/vdhict/vdhinfra.git")
GIT_BRANCH = os.environ.get("GIT_BRANCH", "main")
HA_URL = os.environ.get("HA_URL", "")
HA_TOKEN = os.environ.get("HA_TOKEN", "")


def run(cmd, **kw):
    """subprocess.run wrapper. Forwards env, cwd, etc. — earlier version
    silently dropped these which is why the post-scan commit-back
    appeared to succeed but never actually pushed."""
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    kw.setdefault("timeout", 60)
    return subprocess.run(cmd, **kw)


def clone(workdir: Path) -> bool:
    tok = mint_installation_token()
    if not tok:
        log("argus: no token; cannot scan repo for secrets")
        return False
    remote = GIT_REMOTE.removeprefix("https://")
    res = run(["git", "clone", "--quiet", "--depth", "50", "--branch", GIT_BRANCH,
              f"https://x-access-token:{tok}@{remote}", str(workdir)], timeout=120)
    if res.returncode != 0:
        log(f"argus: clone failed: {res.stderr[:300]}")
        return False
    return True


def ops_event(chg: str, event: str, payload: dict, repo: Path | None = None) -> bool:
    """Append an event to ops/changes.jsonl in the cloned repo and via local CLI. True when written."""
    if not repo:
        return False
    cli = repo / "ops" / "ops"
    if not cli.exists():
        log(f"argus: ops CLI missing at {cli}")
        return False
    res = run(["python3", str(cli), "change", "event", chg, event,
               "--actor", "security-engineer",
               "--payload-json", json.dumps(payload)],
              cwd=str(repo), timeout=15)
    if res.returncode != 0:
        log(f"argus: ops event {event} failed: {res.stderr[:200]}")
        return False
    return True


def finding_id(f: dict) -> str:
    """Stable 12-hex id of a finding; the free text it is derived from stays in the pod log only.
    wq-341: a check that knows a stable identity sets f["key"] (gitleaks: rule|repo-relative file|line|span hash; certs:
    kind|namespace/name), so the id survives the per-run temp clone path and day counters in titles. Without a key
    the id is check|title|target as before."""
    if f.get("key"):
        raw = f"{f.get('check', '')}|key|{f['key']}"
    else:
        raw = "|".join(str(f.get(k, "")) for k in ("check", "title", "target"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


_AR_RE = re.compile(r"ar-\d{3}\Z", re.ASCII)


def record_finding(f: dict) -> dict:
    """Fixed-field projection of a finding for the ops record (must match ops/ops posture_fixed_fields)."""
    r = {"check": f["check"], "severity": f["severity"], "fid": finding_id(f)}
    if isinstance(f.get("accepted_risk"), str) and _AR_RE.match(f["accepted_risk"]):
        r["accepted_risk"] = f["accepted_risk"]
        if f.get("original_severity") in SEVERITIES:
            r["original_severity"] = f["original_severity"]
    return r


def validated_payload(findings: list[dict], checks_run: list[str] | tuple = ()) -> dict:
    """checks_run: every check that ran gets a key in findings_by_check, also with 0 findings, so the record shows
    a GREEN check ran (Argus F5: prove pin_guard_live live) instead of leaving it indistinguishable from not run."""
    by_sev: dict = {}
    by_check: dict = {name: 0 for name in checks_run}
    for f in findings:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
        by_check[f["check"]] = by_check.get(f["check"], 0) + 1
    return {
        "status": "pass",
        "findings_total": len(findings),
        "findings_by_severity": by_sev,
        "findings_by_check": by_check,
        # cap to keep events readable; the tunnel check first: ar-018 C1 and its "not run" escalation read it back
        "findings": [record_finding(f) for f in sorted(findings, key=lambda f: f["check"] != CF_CHECK)[:50]],
    }


def incident_summary(chg: str, f: dict) -> str:
    """Fixed template (ops/ops _PS_INC_SUMMARY); the title is in the pod log under the same fid."""
    return f"posture scan {chg}: {f['check']} {f['severity']} finding {finding_id(f)}"


# wq-342 C6: `change new` / `incident new` now fetch origin/main first (ops/ops _sync_guard, up to 60 s).
NEW_ID_TIMEOUT = 90


def ops_change_new(resource: str, risk: str, repo: Path, summary: str) -> str | None:
    cli = repo / "ops" / "ops"
    res = run(["python3", str(cli), "change", "new", resource, risk,
               "--actor", "security-engineer",
               "--summary", summary,
               "--reason", "daily scheduled posture scan"],
              cwd=str(repo), timeout=NEW_ID_TIMEOUT)
    if res.returncode != 0:
        log(f"argus: change new failed: {res.stderr[:200]}")
        return None
    return res.stdout.strip()


# ── individual checks ───────────────────────────────────────────────────

def gitleaks_relpath(path: str, repo: Path) -> str:
    """Repo-relative path of a gitleaks hit (the scan clones into a fresh temp dir every run)."""
    for base in {str(repo), str(Path(repo).resolve())}:
        if path.startswith(base.rstrip("/") + "/"):
            return path[len(base.rstrip("/")) + 1:]
    while path.startswith("./"):
        path = path[2:]
    return path


def gitleaks_span_hash(repo: Path, rel: str, start, end) -> str:
    """wq-341 C1 (Argus F1): sha256[:16] of the flagged source lines StartLine..EndLine (1-based, inclusive) read
    from the clone, so new content on a baselined line is a NEW finding. Never logged; the repo is public, so the
    hash discloses nothing that is not already there. Unreadable -> a fixed marker (still a stable id)."""
    try:
        s, e = int(start), int(end if end not in (None, "", 0) else start)
        lines = (Path(repo) / rel).read_bytes().split(b"\n")
        if s < 1 or e < s or s > len(lines):
            return "unreadable"
        return hashlib.sha256(b"\n".join(lines[s - 1:e])).hexdigest()[:16]
    except (OSError, ValueError, TypeError):
        return "unreadable"


def gitleaks_findings(data, repo: Path) -> list[dict]:
    """Pure: gitleaks JSON report -> findings (no Match/Secret text ever)."""
    findings = []
    for leak in data or []:
        rel = gitleaks_relpath(leak.get("File", "?"), repo)
        rule, line = leak.get("RuleID", "?"), leak.get("StartLine", "?")
        span = gitleaks_span_hash(repo, rel, line, leak.get("EndLine"))
        findings.append({
            "title": f"gitleaks: {leak.get('Description','potential secret')}",
            "severity": "high",
            "target": rel,
            # wq-341: stable identity, independent of the per-run temp clone dir (the old id changed every run),
            # bound to the flagged content (C1): a new value pasted on a baselined line gets a new id
            "key": f"{rule}|{rel}|{line}|{span}",
            # Never the Match/Secret text: findings are pushed to the PUBLIC repo (Argus 2026-11-27, chg-2026-11-27-004).
            "evidence": f"rule {rule} line {line} fingerprint {rel}:{rule}:{line}",
            "remediation": "rotate secret + remove from history; if false positive, a reviewed entry in " + BASELINE,
            "owner_agent": "infra-ops",
        })
    return findings


def check_gitleaks(repo: Path) -> list[dict]:
    """Run gitleaks against the working tree; flag any leaks."""
    findings = []
    # wq-341 A1: from inside the clone with --source . so paths are repo-relative and the fingerprints in the
    # repo's .gitleaksignore (file:rule:line) match again; with an absolute temp path none of them ever matched.
    res = run(["gitleaks", "detect", "--source", ".", "--no-banner",
               "--no-git", "--redact", "--report-format=json", "--report-path=/tmp/gitleaks.json",
               "--exit-code=0"], cwd=str(repo), timeout=120)
    if res.returncode not in (0, 1):
        log(f"argus: gitleaks unavailable or errored ({res.returncode}): {res.stderr[:200]}")
        return findings
    try:
        with open("/tmp/gitleaks.json") as f:
            data = json.load(f)
    except Exception as e:  # noqa: BLE001
        log(f"argus: gitleaks report unreadable: {e}")
        return findings
    return gitleaks_findings(data, repo)


def check_admin_rbac() -> list[dict]:
    """List ClusterRoleBindings that grant cluster-admin or wildcard verbs."""
    findings = []
    res = run(["kubectl", "get", "clusterrolebinding", "-o", "json"], timeout=30)
    if res.returncode != 0:
        log(f"argus: kubectl crb failed: {res.stderr[:200]}")
        return findings
    try:
        data = json.loads(res.stdout)
    except Exception as e:  # noqa: BLE001
        log(f"argus: crb json: {e}")
        return findings
    for crb in data.get("items", []):
        role = crb.get("roleRef", {}).get("name", "")
        if role != "cluster-admin":
            continue
        for subj in crb.get("subjects") or []:
            kind = subj.get("kind", "?")
            name = subj.get("name", "?")
            ns = subj.get("namespace", "")
            # Allow the well-known system bindings + flux + the user account
            allow = {
                "system:masters", "system:nodes", "system:kube-scheduler",
                "system:kube-controller-manager", "kubeadm:cluster-admins",
            }
            if name in allow:
                continue
            findings.append({
                "title": "ClusterRoleBinding grants cluster-admin",
                "severity": "medium",
                "target": f'{crb["metadata"]["name"]} -> {kind}/{name}{"/"+ns if ns else ""}',
                "evidence": f"roleRef=cluster-admin",
                "remediation": "scope down to specific verbs/resources; cluster-admin is rarely actually needed",
                "owner_agent": "k8s-engineer",
            })
    return findings


def check_exposed_services() -> list[dict]:
    """LoadBalancer / NodePort services without a corresponding HTTPRoute or known internal-only purpose."""
    findings = []
    res = run(["kubectl", "get", "svc", "-A", "-o", "json"], timeout=30)
    if res.returncode != 0:
        return findings
    try:
        data = json.loads(res.stdout)
    except Exception:
        return findings
    # well-known LB IPs allowlist. Each line tagged with its purpose so a
    # future engineer can verify why an entry exists. New LBs added without
    # being added here will surface as low-severity findings — by design.
    expected_lb = {
        "172.16.2.243",  # envoy-external (cluster-wide ingress, Cloudflare tunnel target)
        "172.16.2.241",  # envoy-internal (LAN-only ingress)
        "172.16.2.246",  # synology NAS NFS
        "172.16.2.235",  # observability/promtail-syslog (syslog ingest)
        "172.16.2.236",  # media/plex (Plex direct LAN)
        "172.16.2.237",  # home-automation/home-assistant (direct LAN, HA cli)
        "172.16.2.238",  # home-automation/music-assistant
        "172.16.2.239",  # database/postgres-lb (CNPG read/write split-port)
        "172.16.2.244",  # home-automation/mosquitto (MQTT broker)
        "172.16.2.245",  # storage/minio-lb (offsite backup target)
        "172.16.2.247",  # home-automation/tesla-http-proxy
    }
    for s in data.get("items", []):
        st = s.get("spec", {}).get("type", "")
        if st not in ("LoadBalancer", "NodePort"):
            continue
        name = s["metadata"]["name"]
        ns = s["metadata"]["namespace"]
        ingress = s.get("status", {}).get("loadBalancer", {}).get("ingress", []) or [{}]
        ip = ingress[0].get("ip", "") if ingress else ""
        if st == "LoadBalancer" and ip and ip not in expected_lb:
            findings.append({
                "title": "LoadBalancer Service with non-allowlisted IP",
                "severity": "low",
                "target": f"{ns}/{name}",
                "evidence": f"type={st} ip={ip}",
                "remediation": "verify intentional; if internal-only, consider ClusterIP + HTTPRoute via envoy-internal",
                "owner_agent": "k8s-engineer",
            })
    return findings


def check_certs() -> list[dict]:
    """cert-manager Certificate resources nearing expiry or not Ready."""
    findings = []
    res = run(["kubectl", "get", "certificate", "-A", "-o", "json"], timeout=30)
    if res.returncode != 0:
        return findings
    try:
        items = json.loads(res.stdout).get("items", [])
    except Exception:
        return findings
    now = dt.datetime.now(dt.timezone.utc)
    for c in items:
        meta = c.get("metadata", {})
        st = c.get("status", {})
        not_after_s = st.get("notAfter")
        ready = "False"
        for cond in st.get("conditions") or []:
            if cond.get("type") == "Ready":
                ready = cond.get("status", "Unknown")
                break
        if ready != "True":
            findings.append({
                "title": "Certificate not Ready",
                "severity": "high" if ready == "False" else "medium",
                "target": f'{meta.get("namespace")}/{meta.get("name")}',
                "evidence": f"Ready={ready}",
                "remediation": "kubectl describe certificate; check cert-manager + DNS-01 challenge",
                "owner_agent": "k8s-engineer",
            })
        if not_after_s:
            try:
                not_after = dt.datetime.fromisoformat(not_after_s.replace("Z", "+00:00"))
                days = (not_after - now).days
                if days < 14:
                    findings.append({
                        "key": f'expiry|{meta.get("namespace")}/{meta.get("name")}',   # wq-341: not the day count
                        "title": f"Certificate expires in {days}d",
                        "severity": "high" if days < 7 else "medium",
                        "target": f'{meta.get("namespace")}/{meta.get("name")}',
                        "evidence": f"notAfter={not_after_s}",
                        "remediation": "check renewer; force renewal if needed",
                        "owner_agent": "k8s-engineer",
                    })
            except Exception:
                pass
    return findings


def check_ha_tokens(repo: Path) -> list[dict]:
    """Inspect HA refresh tokens for stale/unknown clients."""
    findings = []
    res = run(["kubectl", "exec", "-n", "home-automation", "deploy/home-assistant", "-c", "app",
               "--", "cat", "/config/.storage/auth"], timeout=30)
    if res.returncode != 0:
        log(f"argus: HA auth read failed: {res.stderr[:200]}")
        return findings
    try:
        data = json.loads(res.stdout)
    except Exception:
        return findings
    tokens = data.get("data", {}).get("refresh_tokens", [])
    now = dt.datetime.now(dt.timezone.utc)
    llats = [t for t in tokens if t.get("token_type") == "long_lived_access_token"]
    findings.append({
        "title": f"HA: {len(tokens)} refresh tokens ({len(llats)} LLATs)",
        "severity": "info",
        "target": "ha.auth.storage",
        "evidence": ", ".join(sorted({t.get("client_name") or "(no-name)" for t in llats}))[:240],
        "remediation": "regular review — revoke unrecognised tokens",
        "owner_agent": "ha-engineer",
    })
    # Tokens unused > 180 days
    for t in tokens:
        lu = t.get("last_used_at")
        if not lu:
            continue
        try:
            d = dt.datetime.fromisoformat(lu.replace("Z", "+00:00"))
            age = (now - d).days
            if age > 180:
                findings.append({
                    "title": f"HA refresh token unused {age}d",
                    "severity": "low",
                    "target": f'ha.auth.storage:{t.get("id","?")[:8]}',
                    "evidence": f"client={t.get('client_name') or t.get('client_id','?')} user_id={t.get('user_id','?')[:8]}",
                    "remediation": "consider revoking via HA Profile → Long-Lived Access Tokens",
                    "owner_agent": "ha-engineer",
                })
        except Exception:
            pass
    return findings


def check_cursus_gast_access(repo: Path) -> list[dict]:
    """chg-2026-10-28-002 Argus F-T3 posture: the LIVE cursus-gast cloudflared
    config must carry originRequest.access on EVERY hostname rule (T3 proved
    the top-level block is not applied), with the AUD list of the git copy on
    main, and every cloudflared pod must have started after the ConfigMap's
    last change. Runs the repo's own golive-check --live (read-only: get on
    the ConfigMap, list pods in cursus-gast; the cluster-health ClusterRole
    already grants both). Its output holds OK/FAIL lines with the first
    hostname label only, never the AUD or the domain."""
    script = repo / "hack" / "ops" / "chg-2026-10-28-002-golive-check.sh"
    if not script.exists():
        return [{
            "title": "cursus-gast Access posture check missing from the repo",
            "severity": "low",
            "target": "cursus-gast/cloudflared-config",
            "evidence": "hack/ops/chg-2026-10-28-002-golive-check.sh not on main",
            "remediation": "restore the check (chg-2026-10-28-002 F-T3)",
            "owner_agent": "k8s-engineer",
        }]
    env = os.environ.copy()
    env["PYTHON"] = sys.executable
    res = run(["bash", str(script), "--live", "--ref", "HEAD"], cwd=str(repo), env=env, timeout=60)
    lines = [l for l in (res.stdout or "").splitlines() if l.strip()]
    log(f"argus: cursus-gast access rc={res.returncode} ({len(lines)} lines)")
    if res.returncode == 0:
        return [{
            "title": "cursus-gast: Access block on every rule, pods fresh",
            "severity": "info",
            "target": "cursus-gast/cloudflared-config",
            "evidence": next((l for l in lines if "RESULT" in l and "LIVE" in l), "LIVE OK")[:240],
            "remediation": "none",
            "owner_agent": "k8s-engineer",
        }]
    bad = [l.replace("golive-check: ", "") for l in lines if " FAIL" in l or l.startswith("golive-check: FAIL")]
    return [{
        "title": "cursus-gast: cloudflared Access check per rule FAILED (guest site may be open)",
        "severity": "high",
        "target": "cursus-gast/cloudflared-config",
        "evidence": ("; ".join(bad) or f"rc={res.returncode}")[:400],
        "remediation": "golive-check.sh --live; put originRequest.access on every hostname rule; "
                       "restart cloudflared after a config change (chg-2026-10-28-002 F-T3)",
        "owner_agent": "k8s-engineer",
    }]


# ── Teamregie (chg-2026-10-30-002, Argus T3) ─────────────────────────────
# The page mypka-teamregie.<domain> is behind Authelia through an Envoy
# SecurityPolicy (extAuth) and must stay ONE person only. (a) the LIVE
# Authelia access_control must hit, for this host, first a two_factor rule
# with subject group:teamregie and nothing else, then a bare deny, both
# before any wildcard, and no rule naming the host may bypass or one_factor;
# (b) a request without a session but with forged Remote-User/Remote-Groups
# must still get 302 to auth.<domain>; a 200 is critical (sev2 incident).
# Findings name the host label only, never the domain (public repo).
TEAMREGIE_LABEL = "mypka-teamregie"
TEAMREGIE_GROUP = "group:teamregie"
KAART_LABEL = "kaart"
GEZIN_LABEL = "gezin"


def _as_list(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


# Minimal, stdlib-only reader for the two sections of Authelia's configuration.yaml these checks need
# (session, access_control). The cluster-health image has no PyYAML and no yq. It understands block
# mappings, block sequences (also "- key: value" items), flow lists [a, b], quoted and plain scalars and
# comments, which is all those two sections use. Anything else raises ValueError, and the callers turn
# that into a red finding, never a green one (fail closed).
class _MiniYamlError(ValueError):
    pass


def _strip_comment(line: str) -> str:
    out, q = [], None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _scalar(v: str):
    v = v.strip()
    if v and v[0] in "|>&*!":
        raise _MiniYamlError("unsupported YAML construct")
    if v.startswith("["):
        if not v.endswith("]") or "[" in v[1:-1] or "{" in v:
            raise _MiniYamlError("unsupported flow sequence")
        inner = v[1:-1].strip()
        return [] if not inner else [_scalar(x) for x in inner.split(",")]
    if v.startswith("{"):
        raise _MiniYamlError("unsupported flow mapping")
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if re.fullmatch(r"[-+]?[0-9]+", v):
        return int(v)
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    return v


def _split_key(text: str):
    if text[:1] in "\"'":
        q = text[0]; end = text.find(q, 1)
        if end < 0 or text[end + 1:end + 2] != ":":
            return None
        return text[1:end], text[end + 2:]
    i = text.find(": ")
    if text.endswith(":") and (i < 0 or i == len(text) - 2):
        return text[:-1], ""
    if i < 0:
        return None
    return text[:i], text[i + 2:]


def _mini_yaml(text: str):
    lines = []
    for raw in text.split("\n"):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise _MiniYamlError("tab indentation")
        t = _strip_comment(raw)
        if t.strip():
            lines.append([len(t) - len(t.lstrip(" ")), t.strip()])

    def block(i, ind):
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            return seq(i, ind)
        return mapping(i, ind)

    def seq(i, ind):
        out = []
        while i < len(lines) and lines[i][0] == ind and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
            item = lines[i][1][1:].strip()
            if not item:
                if i + 1 < len(lines) and lines[i + 1][0] > ind:
                    v, i = block(i + 1, lines[i + 1][0])
                else:
                    v, i = None, i + 1
            elif not item.startswith("[") and _split_key(item) is not None:
                lines[i] = [ind + 2, item]
                v, i = mapping(i, ind + 2)
            else:
                v, i = _scalar(item), i + 1
            out.append(v)
        return out, i

    def mapping(i, ind):
        out = {}
        while i < len(lines) and lines[i][0] == ind:
            kv = _split_key(lines[i][1])
            if kv is None or lines[i][1].startswith("- "):
                raise _MiniYamlError("expected a mapping key")
            k, rest = kv
            if rest.strip():
                out[k], i = _scalar(rest), i + 1
            elif i + 1 < len(lines) and (lines[i + 1][0] > ind or (
                    lines[i + 1][0] == ind and lines[i + 1][1].startswith("- "))):
                out[k], i = block(i + 1, lines[i + 1][0])
            else:
                out[k], i = None, i + 1
        if i < len(lines) and lines[i][0] > ind:
            raise _MiniYamlError("bad indentation")
        return out, i

    if not lines:
        return {}
    v, i = block(0, lines[0][0])
    if i != len(lines):
        raise _MiniYamlError("trailing content")
    return v


def parse_authelia_sections(text: str, keys=("session", "access_control")) -> dict:
    """Cut the named top-level sections out of the full file and parse each with _mini_yaml."""
    out, cur, buf = {}, None, []
    for raw in text.split("\n") + ["__end__:"]:
        top = re.match(r"^([A-Za-z_][\w-]*):(.*)$", raw)
        if top:
            if cur is not None:
                out[cur] = (_mini_yaml("\n".join(buf)) if any(l.strip() for l in buf) else None)
            cur, buf = (top.group(1) if top.group(1) in keys else None), []
            if cur is not None and _strip_comment(top.group(2)).strip():
                raise _MiniYamlError("inline value for a section")
        elif cur is not None:
            buf.append(raw)
    return out


def _teamregie_live_cfg():
    """(cfg, error) for the LIVE Authelia ConfigMap; error is a short string without the domain."""
    res = run(["kubectl", "-n", "security", "get", "configmap", "authelia-configmap", "-o", "json"], timeout=30)
    if res.returncode != 0:
        return None, "ConfigMap unreadable: " + (res.stderr or "")[:160]
    try:
        return parse_authelia_sections(json.loads(res.stdout)["data"]["configuration.yaml"]), None
    except (ValueError, KeyError) as e:
        return None, "Authelia config not parseable by the stdlib reader: " + str(e)[:120]


def _authelia_host(cfg: dict, label: str) -> str:
    cookies = ((cfg.get("session") or {}).get("cookies") or [])
    domain = (cookies[0].get("domain") if cookies else None) or ""
    return f"{label}.{domain}" if domain else ""


def _authelia_rule_matchers(host: str):
    def explicit(r: dict) -> bool:
        if host in _as_list(r.get("domain")):
            return True
        return any(re.fullmatch(rx, host) for rx in _as_list(r.get("domain_regex")))

    def matches(r: dict) -> bool:
        if explicit(r):
            return True
        for d in _as_list(r.get("domain")):
            if d == "*" or (d.startswith("*.") and host.endswith(d[1:])):
                return True
        return False

    return explicit, matches


def _owner_rules_verdict(cfg: dict, label: str) -> tuple[bool, str]:
    """Pure: judge a parsed Authelia configuration. Returns (ok, reason); reason has no domain."""
    host = _authelia_host(cfg, label)
    if not host:
        return False, "no session cookie domain in the Authelia config"
    rules = (cfg.get("access_control") or {}).get("rules") or []
    explicit, matches = _authelia_rule_matchers(host)
    for i, r in enumerate(rules):
        if explicit(r) and r.get("policy") in ("bypass", "one_factor"):
            return False, f"rule {i} names {label} with policy {r.get('policy')}"
    hit = [(i, r) for i, r in enumerate(rules) if matches(r)]
    if len(hit) < 2:
        return False, f"only {len(hit)} rule(s) match {label}; expected two_factor then deny"
    (i1, r1), (i2, r2) = hit[0], hit[1]
    want1 = {"domain": [host], "policy": "two_factor", "subject": [TEAMREGIE_GROUP]}
    got1 = {k: (_as_list(v) if k in ("domain", "subject") else v) for k, v in r1.items()}
    if got1 != want1:
        return False, (f"first rule matching {label} (#{i1}) is not exactly two_factor for "
                       f"{TEAMREGIE_GROUP} on that host (policy {r1.get('policy')}, keys {sorted(r1)})")
    got2 = {k: (_as_list(v) if k == "domain" else v) for k, v in r2.items()}
    if got2 != {"domain": [host], "policy": "deny"}:
        return False, (f"second rule matching {label} (#{i2}) is not a bare deny on that host "
                       f"(policy {r2.get('policy')}, keys {sorted(r2)})")
    return True, f"rules #{i1} two_factor {TEAMREGIE_GROUP}, #{i2} deny, before any wildcard"


def teamregie_rules_verdict(cfg: dict) -> tuple[bool, str]:
    return _owner_rules_verdict(cfg, TEAMREGIE_LABEL)


def kaart_rules_verdict(cfg: dict) -> tuple[bool, str]:
    return _owner_rules_verdict(cfg, KAART_LABEL)


def check_teamregie_authelia_rules() -> list[dict]:
    return _check_owner_authelia_rules(
        TEAMREGIE_LABEL, "teamregie", "check cluster-health RBAC / the config layout (chg-2026-10-30-002 T3)",
        "restore the two mypka-teamregie rules before *.domain (chg-2026-10-30-002 T1/T3)")


def check_kaart_authelia_rules() -> list[dict]:
    return _check_owner_authelia_rules(
        KAART_LABEL, "kaart", "check cluster-health RBAC, the config layout and SecurityPolicy kaart/kaart-authelia",
        "restore the two kaart rules before *.domain and check SecurityPolicy kaart/kaart-authelia")


def _check_owner_authelia_rules(label: str, name: str, unreadable: str, remediation: str) -> list[dict]:
    target = "security/authelia-configmap"
    cfg, err = _teamregie_live_cfg()
    if err:
        return [{"title": f"{name}: Authelia rules could not be checked", "severity": "high", "target": target,
                 "evidence": err, "remediation": unreadable, "owner_agent": "k8s-engineer"}]
    ok, why = _owner_rules_verdict(cfg, label)
    log(f"argus: {name} authelia rules ok={ok}")
    if ok:
        return [{"title": f"{name}: Authelia rules two_factor group then deny", "severity": "info",
                 "target": target, "evidence": why, "remediation": "none", "owner_agent": "k8s-engineer"}]
    return [{"title": f"{name}: Authelia rules for the page are not two_factor group then deny",
             "severity": "high", "target": target, "evidence": why[:400],
             "remediation": remediation,
             "owner_agent": "k8s-engineer"}]


def gezin_rules_verdict(cfg: dict) -> tuple[bool, str]:
    """Check the ordered gezin rules without including the domain in evidence."""
    host = _authelia_host(cfg, GEZIN_LABEL)
    if not host:
        return False, "no session cookie domain in the Authelia config"
    rules = (cfg.get("access_control") or {}).get("rules") or []
    explicit, matches = _authelia_rule_matchers(host)
    hit = [(i, r) for i, r in enumerate(rules) if matches(r)]
    for i, r in hit:
        if explicit(r) and r.get("policy") == "bypass":
            return False, f"rule {i} names gezin with policy bypass"
    if len(hit) < 2:
        return False, f"only {len(hit)} rule(s) match gezin; expected one_factor then deny"
    (i1, r1), (i2, r2) = hit[:2]

    def same_set(values, expected):
        return isinstance(values, list) and all(isinstance(v, str) for v in values) and set(values) == expected

    if (set(r1) != {"domain", "policy", "subject", "networks"}
            or r1["domain"] != [host] or r1["policy"] != "one_factor"
            or not same_set(r1["subject"], {"group:gezin", "group:admins", "group:users"})
            or not same_set(r1["networks"], {"private"})):
        return False, f"first rule matching gezin (#{i1}) must be one_factor for gezin, admins and users on private"
    if r2 != {"domain": [host], "policy": "deny"}:
        return False, f"second rule matching gezin (#{i2}) must be a bare deny on that host"
    for i, r in hit[2:]:
        if explicit(r):
            return False, f"extra explicit rule #{i} for gezin"
    return True, f"rules #{i1} one_factor on private, #{i2} deny, before any wildcard"


def check_gezin_authelia_rules() -> list[dict]:
    target = "security/authelia-configmap"
    cfg, err = _teamregie_live_cfg()
    if err:
        return [{"title": "gezin: Authelia rules could not be checked", "severity": "high", "target": target,
                 "evidence": err, "remediation": "check cluster-health RBAC / the config layout (tsk-2026-10-23-010, Argus C1)",
                 "owner_agent": "k8s-engineer"}]
    ok, why = gezin_rules_verdict(cfg)
    log(f"argus: gezin authelia rules ok={ok}")
    if ok:
        return [{"title": "gezin: Authelia rules one_factor on private then deny", "severity": "info",
                 "target": target, "evidence": why, "remediation": "none", "owner_agent": "k8s-engineer"}]
    return [{"title": "gezin: Authelia rules are not one_factor on private then deny",
             "severity": "high", "target": target, "evidence": why[:400],
             "remediation": "restore the two gezin rules before *.domain (tsk-2026-10-23-010, Argus C1)",
             "owner_agent": "k8s-engineer"}]


def teamregie_probe_verdict(status: int | None, location: str, domain: str) -> tuple[str, str]:
    """Pure: (severity, evidence) for the forged-header probe. Evidence has no domain."""
    if status == 200:
        return "critical", "200 without a session but with forged Remote-User/Remote-Groups: page OPEN"
    if status in (301, 302, 303, 307, 308):
        if location.startswith(f"https://auth.{domain}/"):
            return "info", f"{status} to the Authelia portal (forged headers ignored)"
        return "high", f"{status} but not to the Authelia portal"
    if status in (401, 403):
        return "info", f"{status} (refused, no page)"
    return "low", f"probe got {status if status is not None else 'no response'}; could not prove the page is closed"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):  # noqa: D401 - never follow
        return None


def check_teamregie_forged_header() -> list[dict]:
    return _check_owner_forged_header(
        TEAMREGIE_LABEL, "teamregie", "/",
        "pull the route (pin cluster-wires back) and check SecurityPolicy mypka/teamregie-authelia")


def check_kaart_forged_header() -> list[dict]:
    # /api/kaart is the data itself; only the status line is used, the body is never read.
    return _check_owner_forged_header(
        KAART_LABEL, "kaart", "/api/kaart",
        "pull the HTTPRoute (revert the kaart app) and check SecurityPolicy kaart/kaart-authelia")


def _check_owner_forged_header(label: str, name: str, path: str, remediation: str) -> list[dict]:
    cfg, _err = _teamregie_live_cfg()
    domain = ""
    if cfg:
        cookies = ((cfg.get("session") or {}).get("cookies") or [])
        domain = (cookies[0].get("domain") if cookies else "") or ""
    if not domain:
        return [{"title": f"{name}: forged-header probe could not find the domain", "severity": "low",
                 "target": label, "evidence": "no session cookie domain", "remediation": "inspect",
                 "owner_agent": "k8s-engineer"}]
    req = urllib.request.Request(f"https://{label}.{domain}{path}", method="GET", headers={
        "Remote-User": "argus-forged", "Remote-Groups": "admins,teamregie", "User-Agent": "argus-posture-scan"})
    status, location = None, ""
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=15) as r:
            status = r.status
    except urllib.error.HTTPError as e:
        status, location = e.code, e.headers.get("Location", "") or ""
    except Exception as e:  # noqa: BLE001
        log(f"argus: {name} probe error {type(e).__name__}")
    sev, ev = teamregie_probe_verdict(status, location, domain)
    log(f"argus: {name} forged-header probe -> {status} ({sev})")
    title = (f"{name}: page answers 200 to forged headers without a session (AUTH BYPASS)"
             if sev == "critical" else f"{name}: forged-header probe")
    return [{"title": title, "severity": sev, "target": label, "evidence": ev,
             "remediation": "none" if sev == "info" else remediation,
             "owner_agent": "k8s-engineer"}]


# ── inc-2026-12-15-038 / chg-2026-12-15-011 (Argus A2): the session strip toward the tenant backend ─────────────
STRIP_POLICY = ("network", "strip-session-tenant-internal")
STRIP_ROUTE_CONFIG = "network/envoy-internal/https"
STRIP_HOST_LABEL = "mypka-teamregie"


def strip_policy_verdict(policy: dict | None, gateway: dict | None, route: dict | None) -> tuple[str, str]:
    """Pure: (severity, evidence) for the standing check. Evidence names no domain.

    Green only when: the policy exists, targets Gateway envoy-internal, patches RouteConfiguration
    network/envoy-internal/https (the name Envoy Gateway derives from gateway + listener `https`, which must still
    exist), adds request_headers_to_remove [cookie, authorization] on the vhost of the teamregie host, every
    ancestor reports Accepted=True and Programmed=True for the current generation, and the teamregie route still
    carries exactly that host. A rename of the route config (Envoy Gateway upgrade) or a vanished vhost turns the
    patch un-programmed, so Programmed=True is the live signal that the strip is in the xDS.
    """
    if not policy:
        return "high", "EnvoyPatchPolicy network/strip-session-tenant-internal is missing: the owner's session reaches the tenant backend"
    spec = policy.get("spec") or {}
    tr = spec.get("targetRef") or {}
    if tr.get("kind") != "Gateway" or tr.get("name") != "envoy-internal":
        return "high", f"policy targets {tr.get('kind')}/{tr.get('name')}, not Gateway/envoy-internal"
    patches = spec.get("jsonPatches") or []
    ok_patch = False
    for jp in patches:
        op = jp.get("operation") or {}
        val = [str(v).lower() for v in (op.get("value") or [])] if isinstance(op.get("value"), list) else []
        if (jp.get("name") == STRIP_ROUTE_CONFIG and op.get("op") == "add"
                and op.get("path") == "/request_headers_to_remove" and sorted(val) == ["authorization", "cookie"]
                and f"'{STRIP_HOST_LABEL}." in (op.get("jsonPath") or "")):
            ok_patch = True
    if not ok_patch:
        return "high", "policy no longer removes [cookie, authorization] on the teamregie vhost of " + STRIP_ROUTE_CONFIG
    listeners = [l.get("name") for l in ((gateway or {}).get("spec") or {}).get("listeners") or []]
    if "https" not in listeners:
        return "high", f"gateway envoy-internal has no listener https (listeners {listeners}): route config name changed"
    gen = (policy.get("metadata") or {}).get("generation")
    ancestors = ((policy.get("status") or {}).get("ancestors")) or []
    if not ancestors:
        return "high", "policy has no status: Envoy Gateway did not process it"
    for a in ancestors:
        conds = {c.get("type"): c for c in a.get("conditions") or []}
        for t in ("Accepted", "Programmed"):
            c = conds.get(t) or {}
            if c.get("status") != "True":
                return "high", f"{t}={c.get('status')} ({c.get('reason')}): the strip is not in the live config"
            if gen is not None and c.get("observedGeneration") not in (None, gen):
                return "medium", f"{t} is for generation {c.get('observedGeneration')}, policy is at {gen}"
    hosts = [h for h in (((route or {}).get("spec") or {}).get("hostnames") or [])]
    if not any(h.startswith(STRIP_HOST_LABEL + ".") for h in hosts):
        return "medium", "route mypka/teamregie no longer carries the teamregie host; the patch selects nothing"
    return "info", "Accepted+Programmed, removes [cookie, authorization] on the teamregie vhost, listener https present"


def _get_json(args: list[str]):
    res = run(["kubectl", *args, "-o", "json"], timeout=30)
    if res.returncode != 0:
        return None, (res.stderr or "")[:200]
    try:
        return json.loads(res.stdout), ""
    except ValueError:
        return None, "unparseable"


def check_strip_session_policy() -> list[dict]:
    target = "network/strip-session-tenant-internal"
    pol, err = _get_json(["-n", STRIP_POLICY[0], "get", "envoypatchpolicy", STRIP_POLICY[1]])
    if pol is None and "NotFound" not in err:
        return [_sev_finding("session strip: policy could not be read", "high", target, err or "kubectl failed",
                             "check cluster-health RBAC on envoypatchpolicies (chg-2026-12-15-011 A2)")]
    gw, _ = _get_json(["-n", "network", "get", "gateway", "envoy-internal"])
    rt, _ = _get_json(["-n", "mypka", "get", "httproute", "teamregie"])
    sev, ev = strip_policy_verdict(pol, gw, rt)
    log(f"argus: strip-session policy {sev}")
    title = ("session strip toward the tenant backend is in place" if sev == "info"
             else "session strip toward the tenant backend is NOT in the live config (inc-2026-12-15-038 regresses)")
    return [_sev_finding(title, sev, target, ev, "none" if sev == "info" else
                         "re-check the EnvoyPatchPolicy route config name / vhost after the Envoy Gateway change; "
                         "hack/ops/chg-2026-12-15-011-strip-session-postcheck.sh shows the xds view")]


# ── chg-2026-11-13-002 / wq-140: forge push deploy keys (L5) + pin guard (C3 G5/G6) ─────────────────

PIN_GUARD = "hack/ops/pin-guard/cluster-wires-pin-guard.py"
PIN_GUARD_WORKFLOW = "cluster-wires-pin-guard.yml"
REVOKE_RUNBOOK = "docs/runbooks/forge-deploy-key-revoke.md"
FORGE_PUSH_REGISTRY = "hack/ops/forge-push/deploy-keys.json"
LOKI_URL = os.environ.get("LOKI_URL", "http://loki.observability.svc.cluster.local:3100")
GITHUB_REPO = "vdhict/vdhinfra"
FORGE_LOG_QUERY = '{namespace="devtools", app="forgejo"} |~ "api/internal/(serv/command|hook/(pre|post)-receive)/"'
FORGE_LOG_RE = re.compile(
    r"completed (?:GET|POST) /api/internal/(?:serv/command/(?P<key>\d+)/(?P<sowner>[^/?\s]+)/(?P<srepo>[^/?\s]+)"
    r"\?mode=(?P<mode>\d+)&verb=(?P<verb>[\w-]+)|hook/(?P<hook>pre|post)-receive/(?P<howner>[^/?\s]+)/"
    r"(?P<hrepo>[^/?\s]+)) for \S+ (?P<status>\d{3})")
SESSION_S = 120          # hook lines belong to the receive-pack session that started at most this long before
L4_MATCH_S = 15 * 60     # an L4 line matches a forge push within this distance


def _sev_finding(title: str, severity: str, target: str, evidence: str, remediation: str) -> dict:
    return {"title": title, "severity": severity, "target": target, "evidence": evidence[:400],
            "remediation": remediation, "owner_agent": "k8s-engineer"}


def pin_guard_findings(rc: int, out: str, mode: str) -> list[dict]:
    """Pure: G6. A red or erroring guard is a high finding (sev3 incident) that names the L7 revoke."""
    if rc == 0:
        return []
    what = "RED" if rc == 1 else "ERROR (treat as red)"
    return [_sev_finding(f"pin guard {what} ({mode}): L7 revoke trigger for the forge push deploy keys", "high",
                         "cluster-wires commit pin", out.strip()[-400:],
                         f"revoke every active key in {FORGE_PUSH_REGISTRY} per {REVOKE_RUNBOOK}, then fix the pin")]


def check_pin_guard_live(repo: Path) -> list[dict]:
    """G5: live mode runs daily here (needs no PyYAML; the SA can list gitrepositories)."""
    guard = repo / PIN_GUARD
    if not guard.is_file():
        return pin_guard_findings(2, f"{PIN_GUARD} missing from the clone", "live")
    res = run([sys.executable, str(guard), "--live"], timeout=90)
    return pin_guard_findings(res.returncode, res.stdout + res.stderr, "live")


def ci_pin_guard_findings(latest: dict | None, latest_schedule: dict | None, now: dt.datetime) -> list[dict]:
    """Pure: G6 for CI (a red run on main is a high finding) and G5 (the cron must keep firing)."""
    out: list[dict] = []
    if latest and latest.get("conclusion") == "failure":
        out += pin_guard_findings(1, f"CI run {latest.get('html_url', '?')} on main {latest.get('head_sha', '?')[:12]} "
                                     "concluded failure", "ci")
    if not latest_schedule:
        out.append(_sev_finding("pin guard CI: no scheduled run found", "medium", PIN_GUARD_WORKFLOW,
                                "GitHub lists no event=schedule run", "check the workflow schedule on main"))
    else:
        ts = dt.datetime.fromisoformat(latest_schedule["created_at"].replace("Z", "+00:00"))
        if now - ts > dt.timedelta(hours=48):
            out.append(_sev_finding("pin guard CI: schedule has not fired for 48h", "medium", PIN_GUARD_WORKFLOW,
                                    f"last scheduled run {latest_schedule['created_at']}",
                                    "check the workflow schedule (GitHub disables crons on idle repos)"))
    return out


def ci_staleness_findings(last_green: dict | None, open_issues: list[dict], now: dt.datetime) -> list[dict]:
    """Pure: F3 (Argus wq-140 G6). No green guard run on main for 26h, or an open PIN-GUARD issue older than 24h,
    is high: 11-30..12-03 the guard was red/skipped for three days and issue #95 sat unread."""
    out: list[dict] = []
    ts = (last_green or {}).get("updated_at") or (last_green or {}).get("created_at")
    if not ts:
        out.append(_sev_finding("pin guard CI: no green run on main found", "high", PIN_GUARD_WORKFLOW,
                                "GitHub lists no successful run on main",
                                f"get the guard green on main; a guard that does not run guards nothing ({REVOKE_RUNBOOK})"))
    else:
        age = now - dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if age > dt.timedelta(hours=26):
            out.append(_sev_finding("pin guard CI: no green run on main for 26h", "high", PIN_GUARD_WORKFLOW,
                                    f"last green run {ts} ({last_green.get('html_url', '?')})",
                                    f"get the guard green on main today; until then treat as red ({REVOKE_RUNBOOK})"))
    for i in open_issues or []:
        if not str(i.get("title", "")).startswith("PIN-GUARD") or i.get("pull_request"):
            continue
        opened = dt.datetime.fromisoformat(str(i.get("created_at")).replace("Z", "+00:00"))
        if now - opened > dt.timedelta(hours=24):
            out.append(_sev_finding(f"pin guard CI: issue #{i.get('number')} open for more than 24h", "high",
                                    PIN_GUARD_WORKFLOW, f"{i.get('title', '')[:120]} (opened {i.get('created_at')})",
                                    f"act on the issue: fix the cause or follow {REVOKE_RUNBOOK}, then close it"))
    return out


def _gh_get(url: str):
    headers = {"Accept": "application/vnd.github+json"}
    tok = mint_installation_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if tok and e.code in (403, 404):        # app token without that permission: public repo, read anonymously
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": headers["Accept"]}),
                                        timeout=20) as r:
                return json.load(r)
        raise


def _gh_runs(params: str) -> dict | None:
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{PIN_GUARD_WORKFLOW}/runs?{params}"
    headers = {"Accept": "application/vnd.github+json"}
    tok = mint_installation_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
        runs = json.load(r).get("workflow_runs") or []
    return runs[0] if runs else None


def check_pin_guard_ci() -> list[dict]:
    latest = _gh_runs("branch=main&status=completed&per_page=1")
    sched = _gh_runs("event=schedule&per_page=1")
    green = _gh_runs("branch=main&status=success&per_page=1")
    issues = _gh_get(f"https://api.github.com/repos/{GITHUB_REPO}/issues?state=open&per_page=100") or []
    now = dt.datetime.now(dt.timezone.utc)
    return ci_pin_guard_findings(latest, sched, now) + ci_staleness_findings(green, issues, now)


def parse_forge_log(entries: list[tuple[float, str]]) -> list[dict]:
    """Pure: Loki (epoch seconds, line) -> forge router events. Owner/repo are lower-cased."""
    out = []
    for ts, line in entries:
        m = FORGE_LOG_RE.search(line)
        if not m:
            continue
        if m.group("key"):
            out.append({"ts": ts, "kind": "serv", "key_id": int(m.group("key")),
                        "repo": f"{m.group('sowner')}/{m.group('srepo')}".lower(), "mode": int(m.group("mode")),
                        "verb": m.group("verb"), "status": int(m.group("status"))})
        else:
            out.append({"ts": ts, "kind": m.group("hook"), "repo": f"{m.group('howner')}/{m.group('hrepo')}".lower(),
                        "status": int(m.group("status"))})
    return sorted(out, key=lambda e: e["ts"])


def _l4_pushes(changes_text: str) -> list[dict]:
    out = []
    for line in changes_text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        p = e.get("payload") or {}
        if e.get("event") == "executed" and p.get("kind") == "forge-deploy-key-push" and \
                str(p.get("result", "")).startswith("PUSHED"):
            ts = p.get("ts_push") or e.get("ts")
            try:
                t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
            except (AttributeError, ValueError):
                continue
            out.append({"ts": t, "repo": str(p.get("repo", "")).lower(), "key_id": p.get("public_key_id"),
                        "chg": e.get("chg"), "new": p.get("new")})
    return out


def reconcile_forge_pushes(events: list[dict], l4: list[dict], registry: dict, start: float, end: float) -> list[dict]:
    """Pure L5. The forge records a deploy-key push under the repo OWNER (P1-T8), so the key is identified by the
    SSH serv/command key id in the router log. Each push session of a registered key must have an L4 line."""
    keys = {int(k["public_key_id"]): k["repo"].lower() for k in registry.get("keys", [])
            if k.get("status") == "active" and k.get("public_key_id")}
    if not keys:
        return []
    findings: list[dict] = []
    used: set[int] = set()
    seen_l4: set[tuple] = set()      # identical L4 lines (same chg, repo, key, ts, new) count once
    uniq = []
    for l in l4:
        sig = (l.get("chg"), l["repo"], str(l["key_id"]), l["ts"], l.get("new"))
        if sig not in seen_l4:
            seen_l4.add(sig)
            uniq.append(l)
    l4 = uniq
    revoke = f"revoke the key per {REVOKE_RUNBOOK}, open an incident, then find the actor"
    probes = 0
    pending: list[tuple[dict, str, str]] = []
    for i, s in enumerate(events):
        if s["kind"] != "serv" or s["key_id"] not in keys or not (start <= s["ts"] < end):
            continue
        own = keys[s["key_id"]]
        if s["verb"] != "git-receive-pack":
            continue
        if s["repo"] != own:
            if s["status"] == 200:
                findings.append(_sev_finding(f"forge push audit: deploy key {s['key_id']} got write access outside "
                                             "its repo", "high", s["repo"],
                                             f"key {s['key_id']} registered for {own}; serv/command 200 on {s['repo']}",
                                             revoke))
            else:
                probes += 1   # the push script's control-repo probe: refused, as it must be
            continue
        if s["status"] != 200:
            continue
        # a hook belongs to the latest receive-pack session on the repo that precedes it: stop at the next
        # serv receive-pack session of this key on this repo (a dry run seconds before the real push must not claim its hooks)
        nxt = next((e["ts"] for e in events[i + 1:] if e["kind"] == "serv" and e["verb"] == "git-receive-pack"
                    and e["repo"] == own and e["key_id"] == s["key_id"] and e["ts"] >= s["ts"]), None)
        hooks = [h for h in events[i + 1:] if h["kind"] in ("pre", "post") and h["repo"] == own
                 and 0 <= h["ts"] - s["ts"] <= SESSION_S and (nxt is None or h["ts"] < nxt)]
        pre = next((h for h in hooks if h["kind"] == "pre"), None)
        post = next((h for h in hooks if h["kind"] == "post"), None)
        when = dt.datetime.fromtimestamp(s["ts"], dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if pre and pre["status"] != 200:
            findings.append(_sev_finding(f"forge push audit: refused push by deploy key {s['key_id']} "
                                         "(force, delete or protected ref)", "high", own,
                                         f"{when} pre-receive {pre['status']} on {own}", revoke))
            continue
        if not post:
            continue      # session without a ref update (up to date or dry run)
        pending.append((s, own, when))
    # maximum matching (augmenting paths, nearest line first): file order is not time order and a greedy pick
    # can strand a push whose only line was taken by a neighbour; the forge log carries no sha to match on
    cand = [[j for _, j in sorted((abs(l["ts"] - s["ts"]), j) for j, l in enumerate(l4)
                                  if l["repo"] == own and str(l["key_id"]) == str(s["key_id"])
                                  and abs(l["ts"] - s["ts"]) <= L4_MATCH_S)] for s, own, _ in pending]
    owner: dict[int, int] = {}

    def augment(i: int, seen: set[int]) -> bool:
        for j in cand[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or augment(owner[j], seen):
                owner[j] = i
                return True
        return False

    matched = {i for i in range(len(pending)) if augment(i, set())}
    used = set(owner)
    for i, (s, own, when) in enumerate(pending):
        if i not in matched:
            findings.append(_sev_finding(f"forge push audit: push by deploy key {s['key_id']} without an L4 line",
                                         "high", own, f"{when} receive-pack + post-receive on {own}; no "
                                         "forge-deploy-key-push line within 15 min in ops/changes.jsonl on main",
                                         "if the line exists locally, push ops/changes.jsonl; otherwise " + revoke))
    for j, l in enumerate(l4):
        if j not in used and start <= l["ts"] < end and l["key_id"] and int(l["key_id"]) in keys:
            findings.append(_sev_finding("forge push audit: L4 line without a forge push record", "medium", l["repo"],
                                         f"{l['chg']} claims a push of {str(l.get('new'))[:12]} with key "
                                         f"{l['key_id']}; no matching receive-pack + post-receive in the forge log",
                                         "check the forge log retention and the line's origin"))
    if probes:
        findings.append(_sev_finding(f"forge push audit: {probes} refused control-repo probe(s)", "info", "forge",
                                     "deploy keys were refused outside their repo (expected: push script probe)",
                                     "none"))
    return findings


def loki_forge_entries(start: float, end: float) -> tuple[list[tuple[float, str]], bool]:
    """Forge router lines from Loki, paged forward. Returns (entries, complete)."""
    entries: list[tuple[float, str]] = []
    cursor = int(start * 1e9)
    for _ in range(20):
        q = urllib.parse.urlencode({"query": FORGE_LOG_QUERY, "start": str(cursor), "end": str(int(end * 1e9)),
                                    "limit": "5000", "direction": "forward"})
        with urllib.request.urlopen(f"{LOKI_URL}/loki/api/v1/query_range?{q}", timeout=60) as r:
            data = json.load(r)
        batch = [(int(ts) / 1e9, line) for s in data["data"]["result"] for ts, line in s["values"]]
        entries += batch
        if len(batch) < 5000:
            return entries, True
        cursor = max(int(ts * 1e9) for ts, _ in batch) + 1
    return entries, False


def check_forge_push_audit(repo: Path) -> list[dict]:
    """L5 (chg-2026-11-13-002): reconcile forge deploy-key pushes from the last 26h (minus a 2h grace for the L4
    line to reach main) with the L4 lines in ops/changes.jsonl."""
    reg_path = repo / FORGE_PUSH_REGISTRY
    if not reg_path.is_file():
        return [_sev_finding("forge push audit: registry missing", "medium", FORGE_PUSH_REGISTRY,
                             "deploy-keys.json absent from the clone", "restore the registry")]
    registry = json.loads(reg_path.read_text())
    if not any(k.get("status") == "active" for k in registry.get("keys", [])):
        return [_sev_finding("forge push audit: no active deploy key", "info", FORGE_PUSH_REGISTRY,
                             "nothing to reconcile", "none")]
    now = time.time()
    start, end = now - 26 * 3600, now - 2 * 3600
    try:
        entries, complete = loki_forge_entries(start, end)
    except Exception as e:  # noqa: BLE001 - an unaudited key is a finding, not a pass
        return [_sev_finding("forge push audit could not read the forge log (L5 not run)", "high", "loki",
                             f"{e.__class__.__name__}: {str(e)[:200]}", "fix Loki access; until then " +
                             f"treat the keys as unaudited ({REVOKE_RUNBOOK})")]
    findings = []
    if not complete:
        findings.append(_sev_finding("forge push audit: forge log truncated", "medium", "loki",
                                     "more than 100000 router lines in the window", "raise the page limit"))
    events = parse_forge_log(entries)
    if not events:
        findings.append(_sev_finding("forge push audit: no forge router lines in the window (log gap)", "high",
                                     "loki", "0 serv/hook lines for devtools/forgejo in 24h",
                                     "check promtail/Loki for the forge; until then the keys are unaudited"))
    changes = (repo / "ops" / "changes.jsonl").read_text(errors="replace")
    return findings + reconcile_forge_pushes(events, _l4_pushes(changes), registry, start, end)


# ── chg-2026-11-13-002 K1 (Argus wq-140 delta, wq-169): forge deploy-key inventory ────────────────────
# Rows come from the CNPG exporter custom queries on forge-pg (devtools/forge-pg-oidc-links-queries, primary only,
# pg_monitor column grants): read-only, no exec, independent of the Mini that holds the keys.

INV_DK_QUERY = "max by (deploy_key_id, public_key_id, repo_id, repo) (cnpg_forgejo_deploy_key_mode)"
INV_RULE_COLS = ("deploy_keys", "can_push", "enable_whitelist", "created_unix")
INV_RULE_QUERY = "max by (rule_id, repo_id, repo, rule) (cnpg_forgejo_protected_branch_{col})"
INV_COUNT_QUERY = "max(cnpg_forgejo_inventory_{col})"


def build_forge_inventory(dk: list[dict], cols: dict[str, list[dict]], n_dk: list[dict], n_pb: list[dict]):
    """Pure: Prometheus vectors -> (deploy_keys, rules, problem). A missing or incomplete vector is a problem
    (fail closed): the row counts must equal the series counts."""
    def num(vec):
        try:
            return int(float(vec[0]["value"][1])) if len(vec) == 1 else None
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    want_dk, want_pb = num(n_dk), num(n_pb)
    if want_dk is None or want_pb is None:
        return [], [], "cnpg_forgejo_inventory_* absent (exporter query or pg_monitor grant missing)"
    if len(dk) != want_dk:
        return [], [], f"deploy_key series {len(dk)} != rows {want_dk}"
    keys = []
    for s in dk:
        m = s.get("metric", {})
        try:
            keys.append({"deploy_key_id": int(m["deploy_key_id"]), "public_key_id": int(m["public_key_id"]),
                         "repo_id": int(m["repo_id"]), "repo": m.get("repo", ""), "mode": int(float(s["value"][1]))})
        except (KeyError, IndexError, TypeError, ValueError):
            return [], [], "malformed deploy_key series"
    rules: dict[int, dict] = {}
    for col in INV_RULE_COLS:
        vec = cols.get(col) or []
        if len(vec) != want_pb:
            return [], [], f"protected_branch {col} series {len(vec)} != rows {want_pb}"
        for s in vec:
            m = s.get("metric", {})
            try:
                rid = int(m["rule_id"])
                r = rules.setdefault(rid, {"rule_id": rid, "repo_id": int(m["repo_id"]), "repo": m.get("repo", ""),
                                           "rule": m["rule"]})
                v = int(float(s["value"][1]))
            except (KeyError, IndexError, TypeError, ValueError):
                return [], [], "malformed protected_branch series"
            r["created" if col == "created_unix" else col] = v if col == "created_unix" else bool(v)
    if len(rules) != want_pb or any(len(r) != 4 + len(INV_RULE_COLS) for r in rules.values()):
        return [], [], "protected_branch series do not line up per rule"
    return keys, list(rules.values()), None


def forge_inventory_findings(registry: dict, keys: list[dict], rules: list[dict], problem: str | None) -> list[dict]:
    """Pure: K1 a-d as scan findings; an unreadable inventory is high once any key is active, else medium."""
    if problem:
        active = any(k.get("status") == "active" for k in registry.get("keys", []))
        return [_sev_finding("forge inventory unavailable (K1 not run)", "high" if active else "medium",
                             "forge-pg exporter", problem,
                             "check the forge-pg custom queries and run hack/ops/chg-2026-11-13-002-forge-inventory-"
                             "grant.py; until then " + (f"treat the keys as unaudited ({REVOKE_RUNBOOK})" if active
                                                        else "no deploy key may be created (K1)"))]
    return [_sev_finding(f"forge inventory {f['check']}: {f['evidence'][:120]}", f["severity"], f["target"],
                         f["evidence"], f["remediation"])
            for f in forge_inventory.inventory_findings(registry, keys, rules)]


def check_forge_inventory(repo: Path) -> list[dict]:
    reg_path = repo / FORGE_PUSH_REGISTRY
    if not reg_path.is_file():
        return [_sev_finding("forge inventory: registry missing", "medium", FORGE_PUSH_REGISTRY,
                             "deploy-keys.json absent from the clone", "restore the registry")]
    registry = json.loads(reg_path.read_text())
    keys, rules, problem = build_forge_inventory(
        prom_query(INV_DK_QUERY), {c: prom_query(INV_RULE_QUERY.format(col=c)) for c in INV_RULE_COLS},
        prom_query(INV_COUNT_QUERY.format(col="deploy_keys")),
        prom_query(INV_COUNT_QUERY.format(col="protected_branches")))
    return forge_inventory_findings(registry, keys, rules, problem)


# ── main ────────────────────────────────────────────────────────────────

def post_summary_to_ha(chg: str, findings_by_sev: dict, repo_url_base: str) -> None:
    if not (HA_URL and HA_TOKEN):
        return
    lines = [f"Posture scan **{chg}**:"]
    for sev in ("critical", "high", "medium", "low", "info"):
        n = findings_by_sev.get(sev, 0)
        if n:
            lines.append(f"- {sev}: {n}")
    if repo_url_base:
        lines.append(f"\n[Open ops portal]({repo_url_base}/ops.html)")
    body = {
        "title": f"Argus posture scan — {today()}",
        "message": "\n".join(lines),
        "notification_id": f"argus_scan_{today()}",
    }
    req = urllib.request.Request(
        f"{HA_URL}/api/services/persistent_notification/create",
        method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            log(f"argus: HA notify {r.status}")
    except Exception as e:  # noqa: BLE001
        log(f"argus: HA notify failed: {e}")


# ── Cloudflare tunnels and connectors (ar-018 C1, tsk-2026-12-18-106) ──────
# Which tunnels and connectors exist on the Cloudflare account, read with a
# token that only has Account > Cloudflare Tunnel > Read. GET only. Evidence
# holds counts, status codes and a date: never the token, an account id, a
# tunnel id or name, a domain or an IP address. Targets deliberately do not
# match ar-018, so an accepted risk can never silence a rogue connector.
CF_CHECK = "cloudflare_tunnels"
CF_NO_TUNNEL = "00000000-0000-0000-0000-000000000000"
CF_PREVIOUS_MIN_AGE = dt.timedelta(hours=12)
CF_API = "https://api.cloudflare.com/client/v4"
# The house has two internet lines, balanced per destination: ask several destinations for our own address.
CF_TRACES = tuple(f"https://{h}/cdn-cgi/trace" for h in (
    "www.cloudflare.com", "cloudflare.com", "developers.cloudflare.com", "1.1.1.1", "1.0.0.1"))
CF_EXPECTED_TUNNEL = "cursus-gast"
CF_POD_SELECTOR = "app.kubernetes.io/name=cloudflared"
CF_EXPIRY_HIGH_DAYS, CF_EXPIRY_MEDIUM_DAYS = 30, 60
# Account reads the token must NOT have: 401/403, or a 200 that holds nothing at all.
CF_DENIED_PROBES = ("access/apps", "workers/scripts", "members")


def _cf_get(path: str, token: str, body: bool = True) -> tuple[int, dict]:
    """GET only. (status, body); status 0 = no answer. Never raises, never logs the request.
    body=False: the status alone, the response is never read (it may hold a secret)."""
    req = urllib.request.Request(CF_API + path, method="GET",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
                status, raw = r.status, r.read() if body else b""
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read() if body else b""
    except (OSError, ValueError, http.client.HTTPException):
        return 0, {}
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def _cf_list(path: str, token: str) -> tuple[int, list]:
    """All pages of a list endpoint. Status of the first page that is not a success, else 200; -1 = incomplete.
    Cloudflare documents result_info as count, page, per_page, total_count (no total_pages)."""
    items: list = []
    previous = None
    sep = "&" if "?" in path else "?"
    for page in range(1, 21):
        status, body = _cf_get(f"{path}{sep}page={page}&per_page=50", token)
        if status != 200 or body.get("success") is not True or "result" not in body \
                or not isinstance(body["result"] or [], list):
            return (status if status != 200 else -1), items
        rows = body.get("result") or []
        info = body.get("result_info") or {}
        total = info.get("total_count")
        # An empty page, or the same page again (an endpoint that ignores ?page=), ends the list.
        # Fewer rows than promised is incomplete, never silently cut off.
        if not rows or rows == previous:
            return (-1 if isinstance(total, int) and len(items) < total else 200), items
        previous = rows
        items.extend(rows)
        if isinstance(total, int):
            if len(items) >= info["total_count"]:
                return 200, items
        elif len(rows) < (info.get("per_page") or 50):
            return 200, items
    return -1, items


def _cf_egress_ips() -> set:
    """Every public address the trace destinations see us as; empty = none answered."""
    ips: set = set()
    for url in CF_TRACES:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                for line in r.read().decode("ascii", "replace").splitlines():
                    if line.startswith("ip=") and line[3:].strip():
                        ips.add(line[3:].strip())
        except (OSError, ValueError, http.client.HTTPException):
            pass
    return ips


def _cf_pod_count() -> int | None:
    try:
        res = run(["kubectl", "get", "pods", "-n", "cursus-gast", "-l", CF_POD_SELECTOR, "-o", "json"], timeout=30)
        if res.returncode != 0:
            return None
        return sum(1 for p in json.loads(res.stdout)["items"]
                   if p.get("status", {}).get("phase") == "Running" and not p["metadata"].get("deletionTimestamp"))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def _cf_transient(status: int) -> bool:
    """No answer, rate limit or server error: not measured, not an alarm."""
    return status == 0 or status == 429 or status >= 500


def _cf_origin(value, egress: set) -> str:
    """same | foreign | unknown. same = one of our own addresses. Unknown = no address, or no own address of that
    family. IPv6 compares on /56: without NAT every host of the house has its own address inside the delegation."""
    try:
        o = ipaddress.ip_address(str(value))
    except ValueError:
        return "unknown"
    own = []
    for e in egress:
        try:
            own.append(ipaddress.ip_address(e))
        except ValueError:
            pass
    own = [e for e in own if e.version == o.version]
    if not own:
        return "unknown"
    if o.version == 4:
        return "same" if o in own else "foreign"
    return "same" if any(o in ipaddress.ip_network(f"{e}/56", strict=False) for e in own) else "foreign"


def _cf_readable(path: str, token: str) -> tuple[int, int | None]:
    """(status, NUMBER of results) of one account read, never a name or content. None = not countable."""
    status, body = _cf_get(path, token)
    result = body.get("result")
    if status != 200 or body.get("success") is not True or "result" not in body \
            or not (result is None or isinstance(result, list)):
        return status, None
    info = body.get("result_info")
    total = info.get("total_count") if isinstance(info, dict) else None
    return status, max(len(result or []), total if isinstance(total, int) else 0)


def _cf_finding(key: str, severity: str, title: str, evidence: str, remediation: str) -> dict:
    f = _sev_finding(title, severity, "cloudflare/tunnel-connectors", evidence, remediation)
    f["key"] = key   # stable: day counts and counts must not make a new incident every run
    return f


def _cf_not_run(key: str, title: str, evidence: str, remediation: str) -> dict:
    """(Part of) the check did not run: medium once, high when the previous recorded scan said the same."""
    f = _cf_finding(key, "medium", title, evidence, remediation)
    f["not_run"] = True
    return f


def _cf_previous_fids(workdir: Path) -> set:
    """Finding ids of this check in the last recorded posture scan of at least 12 hours old (ops/changes.jsonl of
    the clone): a second run on the same day says nothing about "again"."""
    fids: set = set()
    before = dt.datetime.now(dt.timezone.utc) - CF_PREVIOUS_MIN_AGE
    try:
        with (workdir / "ops" / "changes.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                if CF_CHECK not in line:
                    continue
                try:
                    evt = json.loads(line)
                    p = evt["payload"]
                    if evt["actor"] == "security-engineer" and evt["event"] == "validated" \
                            and CF_CHECK in p["findings_by_check"] \
                            and dt.datetime.fromisoformat(evt["ts"].replace("Z", "+00:00")) <= before:
                        fids = {f["fid"] for f in p["findings"] if f["check"] == CF_CHECK}
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except (OSError, UnicodeError) as e:
        log(f"argus: cloudflare previous record unreadable ({type(e).__name__})")
    return fids


def check_cloudflare_tunnels(workdir: Path | None = None) -> list[dict]:
    out: list[dict] = []
    try:
        _cf_check(out)
    except Exception as e:  # noqa: BLE001 - keep what was already found; exception text may hold ids
        out.append(_cf_finding("crash", "high", "Cloudflare tunnel check crashed", type(e).__name__,
                               "inspect the Argus pod log"))
    previous = _cf_previous_fids(workdir) if workdir else set()
    for f in out:
        if f.pop("not_run", False) and finding_id(dict(f, check=CF_CHECK)) in previous:
            f["severity"] = "high"
    return out


def _cf_check(out: list[dict]) -> None:
    token = os.environ.get("CF_TUNNEL_READ_TOKEN", "").strip()
    if not token:
        out.append(_cf_not_run("no-token", "Cloudflare tunnel check did not run: no read token",
                               "CF_TUNNEL_READ_TOKEN empty",
                               "check ExternalSecret observability/cloudflare-tunnel-read"))
        return
    # GET /accounts lists nothing for this token (measured 2026-12-22), so the account id comes with the token
    # from 1Password. Never in this repo, a finding or a log.
    acc = os.environ.get("CF_TUNNEL_ACCOUNT_ID", "").strip()
    ids = [acc] if re.fullmatch(r"[0-9a-f]{32}", acc) else []
    # A user token verifies on /user, an account-owned token on its account.
    s_ver, body = _cf_get("/user/tokens/verify", token)
    if not _cf_transient(s_ver) and (s_ver != 200 or body.get("success") is not True) and ids:
        s_ver, body = _cf_get(f"/accounts/{ids[0]}/tokens/verify", token)
    res = body.get("result") if isinstance(body.get("result"), dict) else {}
    state = res.get("status") if res.get("status") in ("active", "disabled", "expired") else "unknown"
    expires, days = "none", None
    try:
        end = dt.datetime.fromisoformat(str(res["expires_on"]).replace("Z", "+00:00"))
        days, expires = (end - dt.datetime.now(dt.timezone.utc)).days, end.date().isoformat()
    except (KeyError, ValueError, TypeError):
        pass
    if s_ver != 200 or state != "active":
        args = ("token-not-active", "Cloudflare tunnel check did not run: token not active",
                f"verify status={s_ver} state={state}", "new token in 1Password, force-sync")
        out.append(_cf_not_run(*args) if _cf_transient(s_ver) else _cf_finding(args[0], "high", *args[1:]))
        return
    if days is None or days < CF_EXPIRY_MEDIUM_DAYS:
        sev = "high" if days is not None and days < CF_EXPIRY_HIGH_DAYS else "medium"
        out.append(_cf_finding("expiry", sev, "Cloudflare tunnel-read token nears its expiry date or has none",
                               f"expires={expires} days={days}",
                               "new token in 1Password before it expires, then update the token register"))
    if not ids:
        out.append(_cf_not_run("no-account", "Cloudflare tunnel check did not run: no account id",
                               f"CF_TUNNEL_ACCOUNT_ID {'not 32 hex' if acc else 'empty'}",
                               "set field account_id on 1Password item cloudflare-tunnel-read, force-sync"))
        return

    pods, egress = _cf_pod_count(), _cf_egress_ips()
    tunnels = connectors = expected = other_live = other_idle = 0
    read_failed: list[int] = []
    for acc in ids:
        status, items = _cf_list(f"/accounts/{acc}/cfd_tunnel?is_deleted=false", token)
        if status != 200:
            read_failed.append(status)
            continue
        for t in items:
            tunnels += 1
            path = f"/accounts/{acc}/cfd_tunnel/{urllib.parse.quote(str(t.get('id')), safe='')}"
            s_con, clients = _cf_list(path + "/connections", token)
            if s_con != 200:
                read_failed.append(s_con)
                continue
            connectors += len(clients)
            if t.get("name") != CF_EXPECTED_TUNNEL:
                other_live += bool(clients)
                other_idle += not clients
                continue
            expected += 1
            if t.get("remote_config") or t.get("config_src") == "cloudflare":
                out.append(_cf_finding("remote-config", "high", "Cloudflare guest tunnel is remotely managed",
                                       "remote config would replace the Access check per rule",
                                       "set the tunnel back to config_src=local (configmap comment)"))
            if pods is None:
                out.append(_cf_not_run("pods-unread", "Cloudflare connector count not compared",
                                       "pod list failed", "check cluster-health RBAC"))
            elif len(clients) != pods:
                out.append(_cf_finding(
                    "connector-count", "high" if len(clients) > pods else "medium",
                    "Cloudflare connector count differs from the pod count",
                    f"connectors={len(clients)} pods={pods}",
                    "unknown connector: rotate the tunnel token; fewer: check the pods"))
            origins = [c.get("origin_ip") for cl in clients for c in (cl.get("conns") or [])]
            seen = [_cf_origin(o, egress) for o in origins]
            if seen.count("unknown") or not egress:
                out.append(_cf_not_run(
                    "origin-unmeasured", "Cloudflare connector origin not compared",
                    f"connections={len(origins)} unknown={seen.count('unknown')} own_address={bool(egress)}",
                    "no origin_ip, or another address family than our egress; check egress to the trace destinations"))
            if seen.count("foreign"):
                out.append(_cf_finding(
                    "origin", "high", "Cloudflare connector from another network than the cluster",
                    f"connections={len(origins)} foreign={seen.count('foreign')}",
                    "rotate the tunnel token; check for a second WAN address first"))
    if read_failed:
        args = ("read-failed", "Cloudflare tunnel check incomplete: tunnel read failed",
                f"failed={len(read_failed)} status={sorted(set(read_failed))}",
                "check the token permission Cloudflare Tunnel Read")
        out.append(_cf_not_run(*args) if all(map(_cf_transient, read_failed))
                   else _cf_finding(args[0], "high", *args[1:]))
    elif not expected:
        out.append(_cf_finding("expected-missing", "medium", "Cloudflare guest tunnel not found on the account",
                               f"tunnels={tunnels}", "tunnel removed on purpose: retire ar-018 and this check"))
    if other_live:
        out.append(_cf_finding("unknown-live", "high", "Cloudflare account has an unknown tunnel with connectors",
                               f"tunnels={other_live}", "find the owner; delete the tunnel or add it here"))
    if other_idle:
        out.append(_cf_finding("unknown-idle", "low", "Cloudflare account has an unused extra tunnel",
                               f"tunnels={other_idle}", "delete it with a setup token when no longer wanted"))

    # What else can the token read? GET only. Zones answer 200 with an empty list without a zone permission.
    s_zone, zones = _cf_list("/zones", token)
    reads = {p: _cf_readable(f"/accounts/{ids[0]}/{p}", token) for p in CF_DENIED_PROBES}
    probes = {p: status for p, (status, _) in reads.items()}
    # Tunnel run token: Cloudflare documents this GET for Tunnel Write only. Asked for a tunnel that does not exist,
    # so no secret can ever cross the line; status only.
    probes["tunnel-token"] = _cf_get(f"/accounts/{ids[0]}/cfd_tunnel/{CF_NO_TUNNEL}/token", token, body=False)[0]
    # A 200 with zero results read nothing (Cloudflare can answer that without the permission). Anything else counts.
    wide = sorted(p for p, s in probes.items() if s == 200 and (p not in reads or reads[p][1] != 0))
    unknown = sorted(p for p, s in probes.items() if s not in (200, 401, 403))
    codes = f"zones status={s_zone} count={len(zones)} " + " ".join(
        f"{p}={s}" + (f" count={'unknown' if reads[p][1] is None else reads[p][1]}" if p in reads and s == 200 else "")
        for p, s in probes.items())
    if zones or wide:
        out.append(_cf_finding("too-wide", "high", "Cloudflare tunnel-read token can read more than tunnels", codes,
                               "limit the token permissions in Cloudflare to Account, Cloudflare Tunnel, Read"))
    elif unknown or s_zone not in (200, 401, 403):
        out.append(_cf_not_run("scope-unmeasured", "Cloudflare token scope not fully measured", codes,
                               "rerun; check the Cloudflare API"))
    out.append(_cf_finding(
        "summary", "info", "Cloudflare tunnels and connectors read",
        f"token={state} expires={expires} accounts={len(ids)} tunnels={tunnels} connectors={connectors} "
        f"pods={pods} {codes}", "none"))


def scan_checks(workdir: Path) -> list:
    """(name, fn) of every posture check, in run order."""
    return [
        ("gitleaks", lambda: check_gitleaks(workdir)),
        ("admin_rbac", check_admin_rbac),
        ("exposed_services", check_exposed_services),
        ("certs", check_certs),
        ("ha_tokens", lambda: check_ha_tokens(workdir)),
        ("cursus_gast_access", lambda: check_cursus_gast_access(workdir)),
        ("teamregie_authelia_rules", check_teamregie_authelia_rules),
        ("kaart_authelia_rules", check_kaart_authelia_rules),
        ("gezin_authelia_rules", check_gezin_authelia_rules),
        ("teamregie_forged_header", check_teamregie_forged_header),
        ("kaart_forged_header", check_kaart_forged_header),
        ("strip_session_policy", check_strip_session_policy),
        ("pin_guard_live", lambda: check_pin_guard_live(workdir)),
        ("pin_guard_ci", check_pin_guard_ci),
        ("forge_push_audit", lambda: check_forge_push_audit(workdir)),
        ("forge_inventory", lambda: check_forge_inventory(workdir)),
        (CF_CHECK, lambda: check_cloudflare_tunnels(workdir)),
    ]


SEVERITIES = ("critical", "high", "medium", "low", "info")


def run_checks(workdir: Path) -> list[dict]:
    all_findings: list[dict] = []
    for name, fn in scan_checks(workdir):
        log(f"argus: check {name}")
        try:
            results = fn()
            log(f"argus: {name} -> {len(results)} finding(s)")
            for f in results:
                f["check"] = name
                if f.get("severity") not in SEVERITIES:  # an unknown severity must not hide a finding
                    f["severity"] = "high"
            all_findings.extend(results)
        except Exception as e:  # noqa: BLE001
            log(f"argus: {name} crashed: {e}")
            all_findings.append({
                "title": f"argus check {name} crashed",
                # F2 (Argus wq-140 G6): a crashed pin-guard check is a guard that did not run = high
                "severity": "high" if name.startswith("pin_guard") or name == CF_CHECK else "low",
                "target": "argus",
                "evidence": str(e)[:200],
                "remediation": "inspect Argus logs",
                "owner_agent": "k8s-engineer",
                "check": name,
            })
    all_findings = apply_accepted_risks(all_findings, load_accepted_risks(workdir))
    for f in all_findings:  # full text to the pod log (Loki, local) only; the record gets record_finding()
        log(f"argus: finding {finding_id(f)} check={f['check']} severity={f['severity']} "
            f"title={str(f.get('title', ''))[:160]!r} target={str(f.get('target', ''))[:120]!r} "
            f"evidence={str(f.get('evidence', ''))[:400]!r} accepted_risk={f.get('accepted_risk')}")
    return all_findings


OPS_LOGS = ("ops/changes.jsonl", "ops/incidents.jsonl")


def rebuild_on_remote(workdir: Path, url: str, branch: str, env: dict) -> str:
    """wq-342 C6 (+ Argus C1): replace our single local commit by origin/<branch> + exactly our own appended lines.
    Never a merge, so a line removed or redacted on main cannot come back. Returns "" on success, else the reason."""
    def g(*a):
        return run(["git", "-C", str(workdir), *a], env=env, timeout=60)
    def show(rev, f):
        r = g("show", f"{rev}:{f}")
        return r.stdout if r.returncode == 0 else ""
    def ids(text):
        return {(json.loads(l).get("chg") or json.loads(l).get("inc")) for l in text.splitlines() if l.strip()}
    own = {}
    for f in OPS_LOGS:
        b, h = show("HEAD~1", f), show("HEAD", f)
        if not h.startswith(b):
            return f"{f}: local commit is not append-only"
        own[f] = h[len(b):]
    if g("fetch", "-q", url, branch).returncode != 0:
        return "fetch failed"
    main = {f: show("FETCH_HEAD", f) for f in OPS_LOGS}
    base_ids = set().union(*(ids(show("HEAD~1", f)) for f in OPS_LOGS))
    new_ids = set().union(*(ids(own[f]) for f in OPS_LOGS)) - base_ids
    taken = sorted(new_ids & set().union(*(ids(main[f]) for f in OPS_LOGS)))
    if taken:
        return f"id(s) {' '.join(taken)} taken on main meanwhile"
    msg = g("log", "-1", "--format=%B").stdout.strip() or "chore(security): Argus posture scan"
    if g("reset", "-q", "--hard", "FETCH_HEAD").returncode != 0:
        return "reset to fetched main failed"
    for f in OPS_LOGS:
        (workdir / f).write_text(main[f] + own[f], encoding="utf-8")
    g("add", *OPS_LOGS)
    if g("commit", "-q", "-m", msg).returncode != 0:
        return "commit after rebuild failed"
    for f in OPS_LOGS:
        if show("HEAD", f) != main[f] + own[f]:
            return f"{f}: rebuilt log is not main + own lines"
    return ""


def commit_and_push(workdir: Path, chg: str) -> int:
    """Commit + push the new events back to the repo. Returns the number of failed steps (0 = recorded).
    C2 (Argus F5 review): a failed commit counts too; requested + closed lines always exist, so there is no
    legitimate "nothing to commit"."""
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = env.get("GIT_AUTHOR_NAME", "argus-bot")
    env["GIT_AUTHOR_EMAIL"] = env.get("GIT_AUTHOR_EMAIL", "argus@bluejungle.net")
    env["GIT_COMMITTER_NAME"] = env["GIT_AUTHOR_NAME"]
    env["GIT_COMMITTER_EMAIL"] = env["GIT_AUTHOR_EMAIL"]
    # git needs user.name / user.email via config too on alpine
    run(["git", "-C", str(workdir), "config", "user.name", env["GIT_AUTHOR_NAME"]])
    run(["git", "-C", str(workdir), "config", "user.email", env["GIT_AUTHOR_EMAIL"]])
    tok = mint_installation_token()
    if not tok:
        log("argus: no token; posture-scan events not pushed")
        return 1
    remote_path = GIT_REMOTE.removeprefix("https://")
    run(["git", "-C", str(workdir), "add", "ops/changes.jsonl", "ops/incidents.jsonl"], env=env)
    commit = run(["git", "-C", str(workdir), "commit", "-m",
                  f"chore(security): Argus posture scan {chg}"], env=env)
    if commit.returncode != 0:
        log(f"argus: commit failed: {commit.stderr[:200]}")
        return 1
    url = f"https://x-access-token:{tok}@{remote_path}"
    push = run(["git", "-C", str(workdir), "push", url, GIT_BRANCH], env=env, timeout=60)
    if push.returncode != 0:
        # wq-342 C6: one retry when main moved (another writer pushed): re-append our own lines onto the new main
        log(f"argus: push rejected, one rebuild + retry: {push.stderr[:200].replace(tok, '***')}")
        try:
            why = rebuild_on_remote(workdir, url, GIT_BRANCH, env)
        except (OSError, ValueError, subprocess.SubprocessError) as e:   # never crash the Job on the retry path
            why = f"rebuild error {type(e).__name__}"
        if why:
            log(f"argus: push failed, not retried: {why}")
            return 1
        push = run(["git", "-C", str(workdir), "push", url, GIT_BRANCH], env=env, timeout=60)
        if push.returncode != 0:
            log(f"argus: push failed after retry: {push.stderr[:300].replace(tok, '***')}")
            return 1
    log("argus: pushed posture-scan events back to repo")
    return 0


# ── wq-341: incident dedup, known-finding baseline, POSTURE_CHECKS drift ────────────────────────────

BASELINE = "hack/ops/posture-baseline.json"
_FID_RE = re.compile(r"[0-9a-f]{12}\Z", re.ASCII)
_SUMMARY_FID_RE = re.compile(r"posture scan chg-\d{4}-\d{2}-\d{2}-\d{3}: [a-z_]+ (?:high|critical) finding ([0-9a-f]{12})\Z",
                             re.ASCII)
_CLOSED_STATES = ("resolved", "closed")
_SEV_RANK = {"sev1": 3, "sev2": 2, "sev3": 1}


def load_baseline(workdir: Path) -> dict[str, dict]:
    """finding_id -> entry from the reviewed baseline. Fail-safe: an unreadable file or a bad entry suppresses
    nothing (more incidents, never fewer). Only check gitleaks may be baselined; other checks go via
    ops/accepted_risks.yaml (ar-NNN, an ADR)."""
    p = workdir / BASELINE
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        entries = data["findings"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        log(f"argus: baseline {BASELINE} unreadable ({type(e).__name__}); nothing suppressed")
        return {}
    out = {}
    for e in entries if isinstance(entries, list) else []:
        if (isinstance(e, dict) and e.get("check") == "gitleaks" and isinstance(e.get("finding_id"), str)
                and _FID_RE.match(e["finding_id"]) and isinstance(e.get("reason"), str) and e["reason"].strip()):
            out[e["finding_id"]] = e
        else:
            log(f"argus: baseline entry ignored (needs check=gitleaks, 12-hex finding_id, reason): {str(e)[:80]}")
    return out


def open_incident_index(incidents_text: str) -> dict[str, list[dict]]:
    """finding_id -> open incidents (oldest first). The id comes from the opened payload's finding_id, else from
    the fixed summary (pre-wq-341 incidents), and from any later event that carries a finding_id (a cleanup link).
    Open = last event is not resolved/closed."""
    incs: dict[str, dict] = {}
    for line in incidents_text.splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        inc = e.get("inc")
        if not isinstance(inc, str):
            continue
        cur = incs.setdefault(inc, {"inc": inc, "severity": None, "fids": set(), "status": None, "seen": set()})
        p = e.get("payload") if isinstance(e.get("payload"), dict) else {}
        if e.get("event") == "opened":
            cur["severity"] = e.get("severity")
            cur["seen"].add(str(e.get("ts", ""))[:10])
            m = _SUMMARY_FID_RE.match(str(p.get("summary", "")))
            if m:
                cur["fids"].add(m.group(1))
        if isinstance(p.get("finding_id"), str) and _FID_RE.match(p["finding_id"]):
            cur["fids"].add(p["finding_id"])
        if isinstance(p.get("seen_again"), str):
            cur["seen"].add(p["seen_again"])
        cur["status"] = e.get("event")
    index: dict[str, list[dict]] = {}
    for cur in incs.values():   # dict order = first appearance = oldest first
        if cur["status"] in _CLOSED_STATES or not cur["fids"]:
            continue
        for fid in cur["fids"]:
            index.setdefault(fid, []).append(cur)
    return index


def incident_action(f: dict, index: dict, baseline: dict, today_s: str, done: set) -> tuple[str, str | None]:
    """Pure dedup decision for one high/critical finding:
    ("baseline", None) reviewed known finding, no incident; ("dup_run", None) same id already handled this run;
    ("seen", inc) open incident exists, add today's seen-again; ("quiet", inc) open incident already seen today;
    ("new", None) open a new incident. An open incident of a LOWER severity does not absorb an escalation."""
    fid = finding_id(f)
    if fid in baseline:
        return "baseline", None
    if fid in done:
        return "dup_run", None
    need = 2 if f["severity"] == "critical" else 1
    for cur in index.get(fid, []):
        if _SEV_RANK.get(cur["severity"], 0) >= need:
            return ("quiet" if today_s in cur["seen"] else "seen"), cur["inc"]
    return "new", None


def record_incidents(workdir: Path, chg: str, findings: list[dict], today_s: str | None = None) -> tuple[int, dict]:
    """Open/refresh incidents for high/critical findings with dedup (wq-341). Returns (failed writes, counts)."""
    today_s = today_s or dt.datetime.now(dt.timezone.utc).date().isoformat()
    cli = workdir / "ops" / "ops"
    inc_log = workdir / "ops" / "incidents.jsonl"
    index = open_incident_index(inc_log.read_text(encoding="utf-8") if inc_log.exists() else "")
    baseline = load_baseline(workdir)
    counts = {"new": 0, "seen": 0, "quiet": 0, "baseline": 0, "dup_run": 0}
    failed = 0
    done: set = set()
    for f in findings:
        if f["severity"] not in ("critical", "high"):
            continue
        fid = finding_id(f)
        act, inc = incident_action(f, index, baseline, today_s, done)
        done.add(fid)
        counts[act] += 1
        if act == "baseline":
            log(f"argus: finding {fid} in {BASELINE} ({baseline[fid].get('reason', '')[:60]}); no incident")
        elif act == "quiet":
            log(f"argus: finding {fid} already on open {inc}, seen today; nothing written")
        elif act == "seen":
            res = run(["python3", str(cli), "incident", "event", inc, "investigated", "--actor", "security-engineer",
                       "--payload-json", json.dumps({"seen_again": today_s, "finding_id": fid, "scan": chg})],
                      cwd=str(workdir), timeout=NEW_ID_TIMEOUT)
            if res.returncode == 0:
                log(f"argus: finding {fid} seen again on open {inc}")
                for cur in index.get(fid, []):
                    if cur["inc"] == inc:
                        cur["seen"].add(today_s)
            else:
                failed += 1
                log(f"argus: UNRECORDED seen-again on {inc} for finding {fid}: {res.stderr[:200]}")
        elif act == "new":
            res = run(["python3", str(cli), "incident", "new", "sev3" if f["severity"] == "high" else "sev2",
                       "--actor", "security-engineer", "--summary", incident_summary(chg, f), "--finding-id", fid],
                      cwd=str(workdir), timeout=NEW_ID_TIMEOUT)
            if res.returncode == 0:
                new_inc = res.stdout.strip()
                log(f"argus: opened incident {new_inc} for finding {fid}: {f['title']}")
                index.setdefault(fid, []).append({"inc": new_inc, "severity": "sev3" if f["severity"] == "high"
                                                  else "sev2", "fids": {fid}, "status": "opened", "seen": {today_s}})
            else:
                failed += 1
                log(f"argus: UNRECORDED incident for finding {fid}: {res.stderr[:200]}")
    log(f"argus: incidents new={counts['new']} seen_again={counts['seen']} already_seen_today={counts['quiet']} "
        f"baseline={counts['baseline']} same_id_this_run={counts['dup_run']}")
    return failed, counts


def posture_checks_drift(workdir: Path) -> str:
    """"" when every scan check is in the clone's ops/ops POSTURE_CHECKS, else the reason. A check missing there makes
    every validated record fail closed in the pod (2026-12-15: strip_session_policy, tsk-2026-12-16-904); the
    unit test hack/ops/test_ops_posture_exemption.py catches it offline, this catches it where it bites."""
    import importlib.machinery
    import importlib.util
    try:
        loader = importlib.machinery.SourceFileLoader("ops_cli_drift", str(workdir / "ops" / "ops"))
        spec = importlib.util.spec_from_loader("ops_cli_drift", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        allowed = set(mod.POSTURE_CHECKS)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - ops/ops may sys.exit at import; that is drift too
        return f"cannot read POSTURE_CHECKS from ops/ops ({type(e).__name__})"
    missing = sorted({n for n, _ in scan_checks(workdir)} - allowed)
    if missing:
        return (f"scan check(s) {', '.join(missing)} missing from ops/ops POSTURE_CHECKS; add them there "
                "(and run python3 -I hack/ops/test_ops_posture_exemption.py)")
    return ""


def main() -> int:
    """Exit 1 (Job Failed -> KubeJobFailed) when the scan could not run or could not record its result.
    Before 2026-12-03 both paths returned 0: from 2026-12-01 every run stopped at `change new` (ops/ops term lint,
    wq-201, has no lists in the pod) and the live pin guard (G5) silently did not run for three days."""
    workdir = Path(tempfile.mkdtemp(prefix="argus-"))
    try:
        if not clone(workdir):
            log("argus: SCAN NOT RUN: clone failed")
            return 1
        drift = posture_checks_drift(workdir)
        if drift:   # wq-341 (b): fail fast and loud instead of a run whose records are all refused
            log(f"argus: SCAN NOT RUN: POSTURE_CHECKS drift: {drift}; exit 1")
            return 1
        chg = ops_change_new("sec.posture_scan", "low", workdir, "daily posture scan")
        if not chg:
            # Run the checks anyway: the findings matter more than the record. Unrecorded = loud.
            all_findings = run_checks(workdir)
            highs = [f for f in all_findings if f["severity"] in ("critical", "high")]
            for f in highs:
                log(f"argus: UNRECORDED {f['severity']} finding: {f['title']}")
            log(f"argus: SCAN RESULT NOT RECORDED (change new failed): {len(all_findings)} finding(s), "
                f"{len(highs)} high/critical; exit 1")
            return 1
        log(f"argus: opened {chg}")
        # no `planned` event (AGR-099); every record below is fixed-field (F5)
        all_findings = run_checks(workdir)

        by_sev: dict = {}
        suppressed = 0
        for f in all_findings:
            by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
            if f.get("accepted_risk"):
                suppressed += 1
        if suppressed:
            log(f"argus: {suppressed} finding(s) suppressed via accepted_risks.yaml")

        unrecorded = 0
        if not ops_event(chg, "validated", validated_payload(all_findings, [n for n, _ in scan_checks(workdir)]), repo=workdir):
            unrecorded += 1
        if not ops_event(chg, "closed", {"outcome": "success"}, repo=workdir):
            unrecorded += 1
        log(f"argus: closed {chg} with {len(all_findings)} finding(s)")

        # high/critical findings: one open incident per finding id (wq-341 dedup + baseline)
        failed, _ = record_incidents(workdir, chg, all_findings)
        unrecorded += failed

        unrecorded += commit_and_push(workdir, chg)

        post_summary_to_ha(chg, by_sev, os.environ.get("REPORT_BASE_URL", ""))
        if unrecorded:
            log(f"argus: SCAN RESULT PARTLY NOT RECORDED: {unrecorded} write(s) refused; exit 1")
            return 1
        return 0
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
