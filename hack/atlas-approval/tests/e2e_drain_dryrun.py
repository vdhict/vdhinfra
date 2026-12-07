#!/usr/bin/env python3
"""wq-368 end-to-end dry run: signed approval -> verifier v3 -> TEST spool -> real drain-spool -> TEST bare repo.

Everything lives in a temp HOME with the production layout (Code/homelab-migration/vdhinfra-opslog,
.local/state/opslog-spool/ops/changes.jsonl, atlas-approvals/inbox). A synthetic change (chg-2099-12-07-001) and a
test-only software sk key (software_sk.py); never the owner key, never a real approval, never the real remote, spool
or worktree. No root: the verifier's root-only state also sits in the temp tree.
    python3 -I hack/atlas-approval/tests/e2e_drain_dryrun.py
"""
import base64
import hashlib
import importlib.util
import json
import os
import pwd
import shutil
import subprocess
import tempfile
import types
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
GENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.invalid", "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}
CHG = "chg-2099-12-07-001"
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS" if ok else "FAIL"), name, detail)


def sh(*a, cwd=None, env=None, check=True):
    p = subprocess.run(a, cwd=cwd, capture_output=True, text=True, env=dict(os.environ, **GENV, **(env or {})), timeout=180)
    if check and p.returncode:
        raise SystemExit(f"{a[:3]} rc={p.returncode}\n{p.stderr[-600:]}")
    return p


H = Path(tempfile.mkdtemp(prefix="wq368-home-", dir=os.path.realpath(tempfile.gettempdir())))
origin = H / "test-origin.git"
seed, wt = H / "seed", H / "Code/homelab-migration/vdhinfra-opslog"
spool = H / ".local/state/opslog-spool"
sh("git", "init", "-q", "--bare", "-b", "main", str(origin))
sh("git", "init", "-q", "-b", "main", str(seed))
for rel in ("ops/ops", "ops/cmdb.yaml", "ops/freeze.yaml", "hack/git-hooks/owner-allow.txt", "hack/git-hooks/term-allow.txt",
            "hack/ops/opslog.py", "hack/ops/opslog.sh", ".gitleaks.toml"):
    if (ROOT / rel).exists():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, seed / rel)
plan = [{"actor": "infra-ops", "chg": CHG, "event": "requested", "payload": {"summary": "synthetic wq-368 dry run"},
         "resource": "test.dryrun", "risk": "high", "ts": "2099-12-07T00:00:00Z"},
        {"actor": "infra-ops", "chg": CHG, "event": "planned", "payload": {"signature_eligible": True,
         "rollback": "none: synthetic"}, "ts": "2099-12-07T00:00:01Z"}]
(seed / "ops/changes.jsonl").write_text("".join(json.dumps(e, separators=(",", ":"), sort_keys=True) + "\n" for e in plan))
(seed / "ops/incidents.jsonl").write_text("")
sh("git", "add", "-A", cwd=seed)
sh("git", "commit", "-qm", "seed", cwd=seed)
sh("git", "push", "-q", str(origin), "main", cwd=seed)
wt.parent.mkdir(parents=True)
sh("git", "clone", "-q", str(origin), str(wt))
sh("git", "checkout", "-q", "--detach", "origin/main", cwd=wt)
sh("git", "config", "user.email", "opslog@test.invalid", cwd=wt)
hooks = H / "hooks"
hooks.mkdir()
sh("git", "config", "core.hooksPath", str(hooks), cwd=wt)          # no hooks: the test origin only
(spool / "ops").mkdir(parents=True, mode=0o700)
spool_file = spool / "ops/changes.jsonl"
os.close(os.open(spool_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))   # as drain-spool creates it
check("D0 worktree remote is the TEST bare repo", sh("git", "remote", "get-url", "origin", cwd=wt).stdout.strip() == str(origin))

# ---- verifier v3, every path inside the temp HOME
spec = importlib.util.spec_from_file_location("verifier", HERE.parent / "atlas-approval-verify.py")
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)
root = H / "root-state"
for sub in ("etc", "var"):
    (root / sub).mkdir(parents=True)
v.ALLOWED, v.REVOKED, v.UV_EXEMPT = (str(root / "etc" / n) for n in ("allowed_signers", "revoked_keys", "uv_exempt"))
v.VAR = str(root / "var")
v.GRANTED, v.PROCESSED, v.REJECTED, v.REPLAY, v.OUTBOX = (str(root / "var" / n) for n in
                                                         ("granted", "processed", "rejected", "replay", "outbox"))
v.OWNER = pwd.getpwuid(os.getuid()).pw_name
v.PROPOSALS = str(wt / "ops/changes.jsonl")
v.SPOOL = str(spool_file)
v.INBOX = str(H / "atlas-approvals/inbox")
os.makedirs(v.INBOX)
v.notify = lambda *a, **k: None
LOG = []
v.log = LOG.append
open(v.REVOKED, "w").close()
open(v.UV_EXEMPT, "w").close()
m = types.ModuleType("sk")
exec((HERE / "software_sk.py").read_text().replace("SEED = bytes(range(32))", "SEED = bytes([7] * 32)"), m.__dict__)
fp = v._fp(base64.b64decode(m.PUBLIC_KEY.split()[1]))
Path(v.ALLOWED).write_text(f'sander namespaces="atlas-approval" {m.PUBLIC_KEY}\n')
print(f"test key (software, seed 7): {fp[:15]}")

pbytes = v.proposal_bytes(CHG, v.read_log())[0]
now = datetime.now(timezone.utc).replace(microsecond=0)
z = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
nonce = hashlib.sha256(b"wq368-dryrun" + z(now).encode()).hexdigest()[:32]
fields = [("change-id", CHG), ("decision", "approve"), ("approved-text", f"Approve {CHG}: synthetic dry run"),
          ("proposal-source", "vdhinfra-opslog/ops/changes.jsonl#requested,planned"),
          ("proposal-sha256", hashlib.sha256(pbytes).hexdigest()), ("issued-at", z(now)),
          ("expires-at", z(now + timedelta(minutes=10))), ("nonce", nonce), ("signer", "sander"), ("signer-key", fp)]
doc = ("atlas-approval-v1\n" + "".join(f"{k}: {val}\n" for k, val in fields)).encode()
name = f"{CHG}.{nonce}.approval"
(Path(v.INBOX) / name).write_bytes(doc)
(Path(v.INBOX) / (name + ".sig")).write_text(m.signature(doc, 5))
v.handle(name, False)
check("D1 verifier accepted and granted", os.path.exists(os.path.join(v.GRANTED, f"{CHG}.{nonce}.json")), LOG[-1][:70])
lines = [l for l in spool_file.read_text().splitlines(keepends=True) if l.strip()]
rec = lines[0] if lines else ""
check("D2 exactly one approved record in the TEST spool", len(lines) == 1 and json.loads(rec)["event"] == "approved"
      and json.loads(rec)["chg"] == CHG)
check("D3 spool still user-owned 0600", os.stat(spool_file).st_uid == os.getuid() and (os.stat(spool_file).st_mode & 0o777) == 0o600)
check("D4 the worktree log was not written by the verifier", '"approved"' not in (wt / "ops/changes.jsonl").read_text())

# ---- the real drain-spool against the TEST origin
env = {"OPSLOG_WT": str(wt), "OPSLOG_SPOOL": str(spool)}   # term lists stay at the real ~/.config (fail closed)
env.pop("GIT_AUTHOR_NAME", None)
dry = subprocess.run([str(wt / "hack/ops/opslog.sh"), "drain-spool", "--dry-run"], capture_output=True, text=True,
                     env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", **env), timeout=300)
check("D5 drain-spool --dry-run passes the checks (term fence + gitleaks), writes nothing",
      dry.returncode == 0 and "1 new" in dry.stdout, (dry.stdout + dry.stderr).strip()[-140:])
before = sh("git", "rev-parse", "main", cwd=origin).stdout.strip()
p = subprocess.run([str(wt / "hack/ops/opslog.sh"), "drain-spool"], capture_output=True, text=True,
                   env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", **env), timeout=300)
on_main = sh("git", "show", "main:ops/changes.jsonl", cwd=origin).stdout
check("D6 drain-spool pushed the record to the TEST bare repo main", p.returncode == 0 and on_main.endswith(rec),
      (p.stdout + p.stderr).strip()[-140:])
who = sh("git", "log", "-1", "--format=%an|%s", "main", cwd=origin).stdout.strip()
check("D7 bot commit, one line, actor=user", who == f"Atlas ops-log|ops(log): drain-spool 1 line(s) {CHG} actor=user", who)
check("D8 spool emptied, path kept, pending moved to drained-*", spool_file.exists() and spool_file.stat().st_size == 0
      and any(n.startswith("drained-") for n in os.listdir(spool / "ops")))

# ---- an outbox re-send of the same record is deduped: no new commit
after = sh("git", "rev-parse", "main", cwd=origin).stdout.strip()
v.append_spool(rec)
p2 = subprocess.run([str(wt / "hack/ops/opslog.sh"), "drain-spool"], capture_output=True, text=True,
                    env=dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", **env), timeout=300)
check("D9 re-sent record deduped (no new commit, still one copy)", p2.returncode == 0 and before != after
      and sh("git", "rev-parse", "main", cwd=origin).stdout.strip() == after
      and sh("git", "show", "main:ops/changes.jsonl", cwd=origin).stdout.count(rec) == 1)

# ---- after the worktree follows main, the verifier sees the change as decided (also via its grant)
sh("git", "merge", "-q", "--ff-only", "origin/main", cwd=wt)
check("D10 decided after drain (log) and before (grant)", v.already_decided(CHG, v.read_log())
      and v.already_decided(CHG, b""))
print(f"temp HOME: {H}")
print(f"{sum(results)}/{len(results)} passed")
raise SystemExit(0 if all(results) else 1)
