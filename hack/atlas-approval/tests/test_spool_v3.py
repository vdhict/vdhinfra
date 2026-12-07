#!/usr/bin/env python3
"""v3 tests (wq-368): proposals from the ops-log worktree, records to the opslog spool via a root-only outbox.

Real ssh-keygen, test-only software sk keys (software_sk.py), a temp tree. No root, nothing under /usr/local or the
real spool/worktree is touched.   python3 -I tests/test_spool_v3.py
"""
import base64
import hashlib
import importlib.util
import json
import os
import pwd
import stat
import tempfile
import types
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = open(os.path.join(HERE, "software_sk.py")).read()


def sk_key(seed_byte):
    m = types.ModuleType(f"sk{seed_byte}")
    exec(SRC.replace("SEED = bytes(range(32))", f"SEED = bytes([{seed_byte}] * 32)"), m.__dict__)
    return m


spec = importlib.util.spec_from_file_location("verifier", os.path.join(HERE, "..", "atlas-approval-verify.py"))
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

T = tempfile.mkdtemp(prefix="verifier-v3-", dir=os.path.realpath(tempfile.gettempdir()))
for sub in ("etc", "var", "inbox", "wt/ops", "spool/ops", "elsewhere"):
    os.makedirs(os.path.join(T, sub))
v.ALLOWED, v.REVOKED, v.UV_EXEMPT = (os.path.join(T, "etc", n) for n in ("allowed_signers", "revoked_keys", "uv_exempt"))
v.VAR = os.path.join(T, "var")
v.GRANTED, v.PROCESSED, v.REJECTED, v.REPLAY, v.OUTBOX = (
    os.path.join(T, "var", n) for n in ("granted", "processed", "rejected", "replay", "outbox"))
v.INBOX = os.path.join(T, "inbox")
v.PROPOSALS = os.path.join(T, "wt", "ops", "changes.jsonl")
v.SPOOL = os.path.join(T, "spool", "ops", "changes.jsonl")
v.OWNER = pwd.getpwuid(os.getuid()).pw_name
v.notify = lambda *a, **k: None
LOG = []
v.log = LOG.append
open(v.REVOKED, "w").close()
open(v.UV_EXEMPT, "w").close()
open(v.SPOOL, "w").close()
open(v.PROPOSALS, "w").close()

yk = sk_key(2)
FP = v._fp(base64.b64decode(yk.PUBLIC_KEY.split()[1]))
with open(v.ALLOWED, "w") as fh:
    fh.write(f'sander namespaces="atlas-approval" {yk.PUBLIC_KEY}\n')

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS" if ok else "FAIL"), name, detail)


def plan(chg, path=None):
    lines = [json.dumps({"actor": "infra-ops", "chg": chg, "event": "requested", "payload": {"summary": "test"}}),
             json.dumps({"actor": "infra-ops", "chg": chg, "event": "planned",
                         "payload": {"signature_eligible": True, "rollback": "test rollback"}})]
    with open(path or v.PROPOSALS, "a") as fh:
        fh.write("\n".join(lines) + "\n")
    return v.proposal_bytes(chg, open(path or v.PROPOSALS, "rb").read())[0]


def doc_for(chg, nonce, pbytes, decision="approve"):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    z = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
    verb = "Approve" if decision == "approve" else "Reject"
    fields = [("change-id", chg), ("decision", decision), ("approved-text", f"{verb} {chg}: test"),
              ("proposal-source", "test"), ("proposal-sha256", hashlib.sha256(pbytes).hexdigest()),
              ("issued-at", z(now)), ("expires-at", z(now + timedelta(minutes=10))), ("nonce", nonce),
              ("signer", "sander"), ("signer-key", FP)]
    return ("atlas-approval-v1\n" + "".join(f"{k}: {val}\n" for k, val in fields)).encode()


def submit(chg, nonce, pbytes, decision="approve"):
    d = doc_for(chg, nonce, pbytes, decision)
    name = f"{chg}.{nonce}.approval"
    with open(os.path.join(v.INBOX, name), "wb") as fh:
        fh.write(d)
    with open(os.path.join(v.INBOX, name + ".sig"), "w") as fh:
        fh.write(yk.signature(d, 5))
    v.handle(name, False)
    return name


def granted(chg, nonce):
    return os.path.exists(os.path.join(v.GRANTED, f"{chg}.{nonce}.json"))


def spool_lines():
    return [json.loads(l) for l in open(v.SPOOL).read().splitlines() if l.strip()]


def outbox(chg, nonce, sent=False):
    return os.path.exists(os.path.join(v.OUTBOX, *(["sent"] if sent else []), f"{chg}.{nonce}.jsonl"))


# S1 accepted approval: exactly one `approved` line in the spool, outbox copy moved to sent/, spool still user-owned
os.chmod(v.SPOOL, 0o600)          # as drain-spool creates it
c, n = "chg-2099-02-01-001", "1" * 32
submit(c, n, plan(c))
sl = [e for e in spool_lines() if e["chg"] == c]
check("S1 granted", granted(c, n), LOG[-1][:90])
check("S1 exactly one approved line in the spool", len(sl) == 1 and sl[0]["event"] == "approved"
      and sl[0]["actor"] == "user" and sl[0]["payload"]["nonce"] == n)
check("S1 outbox record moved to sent/", outbox(c, n, sent=True) and not outbox(c, n))
st = os.stat(v.SPOOL)
check("S1 spool still owned by the user, mode 0600", st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o600)
check("S1 nothing written to the proposal log", '"approved"' not in open(v.PROPOSALS).read())

# S2 a reject decision records `rejected`
c, n = "chg-2099-02-01-002", "2" * 32
submit(c, n, plan(c), decision="reject")
sl = [e for e in spool_lines() if e["chg"] == c]
check("S2 reject -> one `rejected` line", len(sl) == 1 and sl[0]["event"] == "rejected", LOG[-1][:90])

# S3 double approval while the log still lags (no approved line in the proposal log yet): refused via the grant
c3, n3a, n3b = "chg-2099-02-01-003", "3" * 32, "4" * 32
p3 = plan(c3)
submit(c3, n3a, p3)
submit(c3, n3b, p3)
check("S3 second approval refused although the log lags", granted(c3, n3a) and not granted(c3, n3b)
      and "no longer awaiting" in LOG[-1], LOG[-1][:110])

# S4 spool missing: the approval is still granted (no refusal); the record waits in the outbox; a later flush lands it
os.rename(v.SPOOL, v.SPOOL + ".away")
c, n = "chg-2099-02-01-004", "5" * 32
submit(c, n, plan(c))
check("S4 granted with the spool missing", granted(c, n) and not any("REJECT" in l and c in l for l in LOG))
check("S4 record kept in the outbox", outbox(c, n) and not os.path.exists(v.SPOOL),
      "verifier did not create the spool" if not os.path.exists(v.SPOOL) else "SPOOL CREATED")
os.rename(v.SPOOL + ".away", v.SPOOL)
v.flush_outbox()
check("S4 later flush puts it in the spool exactly once", [e["chg"] for e in spool_lines()].count(c) == 1
      and outbox(c, n, sent=True))

# S5 spool replaced by a symlink to another file: refused, the target is not written, record stays in the outbox
target = os.path.join(T, "elsewhere", "target.jsonl")
open(target, "w").close()
os.rename(v.SPOOL, v.SPOOL + ".real")
os.symlink(target, v.SPOOL)
c, n = "chg-2099-02-01-005", "6" * 32
submit(c, n, plan(c))
check("S5 symlinked spool: target untouched, record in outbox", os.path.getsize(target) == 0 and outbox(c, n), LOG[-1][:110])
os.rename(v.SPOOL, os.path.join(T, "elsewhere", "old-link"))
os.rename(v.SPOOL + ".real", v.SPOOL)
v.flush_outbox()
check("S5 after repair the record lands", [e["chg"] for e in spool_lines()].count(c) == 1)

# S6 a directory in the spool path is a symlink (ops -> elsewhere): refused
real_ops = os.path.join(T, "spool", "ops")
os.rename(real_ops, os.path.join(T, "spool", "ops.real"))
os.makedirs(os.path.join(T, "elsewhere", "ops"))
open(os.path.join(T, "elsewhere", "ops", "changes.jsonl"), "w").close()
os.symlink(os.path.join(T, "elsewhere", "ops"), real_ops)
try:
    v.append_spool('{"x": 1}\n')
    ok = False
except Exception as e:
    ok = True
    why = f"{type(e).__name__}"
check("S6 symlinked directory in the spool path refused", ok and os.path.getsize(os.path.join(T, "elsewhere", "ops", "changes.jsonl")) == 0, why if ok else "")
os.rename(real_ops, os.path.join(T, "elsewhere", "old-ops-link"))
os.rename(os.path.join(T, "spool", "ops.real"), real_ops)

# S7 owner check on the OPEN fd: the spool resolves to a file not owned by the owner -> refused before any write.
#     (As non-root we cannot make a root-owned file; the second _owner_uid() call is the fd check, the first the walk.)
calls = []
real_owner = v._owner_uid
v._owner_uid = lambda: (calls.append(1), os.getuid() if len(calls) == 1 else os.getuid() + 1)[1]
before = os.path.getsize(v.SPOOL)
try:
    v.append_spool('{"x": 1}\n')
    ok = False
except ValueError as e:
    ok = "owned by" in str(e)
v._owner_uid = real_owner
check("S7 fd owned by someone else refused, nothing written", ok and os.path.getsize(v.SPOOL) == before)

# S8 multi-line / no-newline records are refused (one record = one line)
bad = 0
for rec in ('{"a":1}', '{"a":1}\n{"b":2}\n'):
    try:
        v.append_spool(rec)
    except ValueError:
        bad += 1
check("S8 only single-line records are appended", bad == 2)

# S9 proposal log reached through a symlink (file or directory): refused, nothing granted
fake = os.path.join(T, "elsewhere", "fake.jsonl")
c, n = "chg-2099-02-01-009", "9" * 32
p9 = plan(c, path=fake)
keep = v.PROPOSALS
v.PROPOSALS = os.path.join(T, "wt", "ops", "link.jsonl")
os.symlink(fake, v.PROPOSALS)
submit(c, n, p9)
check("S9 symlinked proposal log refused", not granted(c, n) and "REJECT" in LOG[-1], LOG[-1][:110])
os.symlink(os.path.join(T, "elsewhere"), os.path.join(T, "wt", "dirlink"))
v.PROPOSALS = os.path.join(T, "wt", "dirlink", "fake.jsonl")
n2 = "a" * 32
submit(c, n2, p9)
check("S9 symlinked directory in the proposal path refused", not granted(c, n2) and "REJECT" in LOG[-1], LOG[-1][:110])
v.PROPOSALS = keep

# S10 a re-sent record (outbox retried after a spool write that DID land): duplicate exact line only
c, n = "chg-2099-02-01-010", "b" * 32
submit(c, n, plan(c))
line = open(os.path.join(v.OUTBOX, "sent", f"{c}.{n}.jsonl")).read()
v.append_spool(line)
dups = [l for l in open(v.SPOOL).read().splitlines(keepends=True) if l == line]
check("S10 a retry produces an EXACT duplicate (drain-spool dedupes exact lines)", len(dups) == 2)

# S11 line splitting parity: _lines() == file iteration on a log with a CR inside a value and no final newline
crlog = os.path.join(T, "elsewhere", "cr.jsonl")
with open(crlog, "wb") as fh:
    fh.write(b'{"chg":"x","s":"a\\rb"}\n{"chg":"y"}\r\n{"chg":"z"}')
with open(crlog, "rb") as fh:
    it = list(fh)
check("S11 _lines() splits exactly like file iteration", list(v._lines(open(crlog, "rb").read())) == it)

# S12 every spool line carries actor+chg+event+ts and is one JSON object (what drain-spool requires)
okl = all(isinstance(e, dict) and e.get("actor") and e.get("chg") and e.get("event") and e.get("ts") for e in spool_lines())
check("S12 spool lines are drain-spool shaped", okl and len(spool_lines()) >= 6)

print(f"{sum(results)}/{len(results)} passed")
raise SystemExit(0 if all(results) else 1)
