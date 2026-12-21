#!/usr/bin/env python3
"""F5 (Argus wq-140 G6, chg-2026-11-13-002): ops/ops fixed-field exemption for the in-cluster posture scan.

    python3 -I hack/ops/test_ops_posture_exemption.py [-v]
    OPS_UNDER_TEST=/path/to/other/ops python3 -I hack/ops/test_ops_posture_exemption.py   # e.g. red-at-base

Runs a temp COPY of ops/ops with NO client/family lists (HOME and the filter dir point at empty temp dirs), the way
the scan pod runs it. The exact posture-scan shapes must be written; every free-text variant, also from actor
security-engineer, must still be refused fail-closed and leave the logs byte-identical. Hermetic: no real list is
read. The one case that needs client_filter (a synthetic term from that actor with lists present) uses a throwaway
HMAC key + synthetic term and is skipped where client_filter.py is absent.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
OPS = Path(os.environ.get("OPS_UNDER_TEST") or ROOT / "ops" / "ops")
SCRIPTS = ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts"
FILTER_DIR = Path.home() / "Code/pka-wires/chase/bin"
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name          # lib.py makes its dirs under DATA_DIR at import time
sys.path.insert(0, str(SCRIPTS))
import ops_security_scan as scan  # noqa: E402

CHG = "chg-2026-12-06-001"
SYNTH = "zqxsyntheticco"   # synthetic client term, never a real one
NASTY = f"svc {SYNTH} leaked https://x.example/{SYNTH} Traceback: KeyError('{SYNTH}')"


def load_ops():
    loader = importlib.machinery.SourceFileLoader("ops_cli", str(OPS))
    spec = importlib.util.spec_from_loader("ops_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def findings():
    fs = []
    for i, check in enumerate(sorted(scan.scan_checks(Path("/nonexistent")), key=lambda x: x[0])):
        fs.append({"check": check[0], "severity": scan.SEVERITIES[i % 5], "title": f"{NASTY} {i}",
                   "target": NASTY, "evidence": NASTY, "remediation": NASTY, "owner_agent": "k8s-engineer"})
    fs.append({"check": "certs", "severity": "info", "original_severity": "high", "accepted_risk": "ar-018",
               "accepted_risk_adr": NASTY, "title": NASTY, "target": NASTY})
    fs.append({"check": "certs", "severity": "info", "original_severity": "high", "accepted_risk": NASTY,
               "title": NASTY, "target": NASTY})
    return fs


class Base(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="ops-ps-test."))
        (self.t / "ops/locks").mkdir(parents=True)
        (self.t / "home").mkdir()
        (self.t / "nofilter").mkdir()
        shutil.copy(OPS, self.t / "ops/ops")
        shutil.copy(ROOT / "ops/freeze.yaml", self.t / "ops/freeze.yaml")
        shutil.copy(ROOT / "hack/ops/fixtures/ops-cmdb.yaml", self.t / "ops/cmdb.yaml")   # never the live cmdb
        (self.t / "ops/changes.jsonl").write_text(json.dumps({"chg": CHG, "ts": "2026-12-06T03:00:00Z",
                                                              "event": "requested"}) + "\n")
        (self.t / "ops/incidents.jsonl").write_text("")

    def tearDown(self):
        shutil.move(str(self.t), str(self.t) + ".done")   # no rm (AGR-121); temp dir under $TMPDIR

    def env(self, **extra):
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.t / "home"), "OPS_LINT_TEST": "1",
             "OPS_LINT_FILTER_DIR": str(self.t / "nofilter")}
        e.update(extra)
        return e

    def ops(self, *args, env=None):
        before = self.logs()
        r = subprocess.run([sys.executable, "-I", str(self.t / "ops/ops"), *args], capture_output=True, text=True,
                           env=env or self.env(), timeout=30)
        self.assertNotIn(SYNTH, r.stdout + r.stderr)
        return r, before

    def logs(self):
        return (self.t / "ops/changes.jsonl").read_bytes() + b"\0" + (self.t / "ops/incidents.jsonl").read_bytes()

    def accepted(self, *args):
        r, before = self.ops(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.logs(), before)
        self.assertNotIn(SYNTH.encode(), self.logs())
        return r

    def refused(self, *args, why="fail closed"):
        r, before = self.ops(*args)
        self.assertNotEqual(r.returncode, 0, f"accepted: {args}")
        self.assertIn(why, r.stderr)
        self.assertEqual(self.logs(), before, "log changed after refusal")

    def event(self, kind, payload, chg=CHG, actor="security-engineer"):
        return ("change", "event", chg, kind, "--actor", actor, "--payload-json", json.dumps(payload))

    def new(self, summary="daily posture scan", reason="daily scheduled posture scan", resource="sec.posture_scan",
            risk="low", actor="security-engineer", extra=()):
        return ("change", "new", resource, risk, "--actor", actor, "--summary", summary, "--reason", reason, *extra)

    def inc(self, summary, sev="sev3", actor="security-engineer"):
        return ("incident", "new", sev, "--actor", actor, "--summary", summary)


class ExactShapesAccepted(Base):
    def test_change_new(self):
        self.accepted(*self.new())

    def test_validated_from_scan(self):
        self.accepted(*self.event("validated", scan.validated_payload(findings())))

    def test_validated_empty(self):
        self.accepted(*self.event("validated", scan.validated_payload([])))

    def test_validated_green_checks_listed(self):
        names = [n for n, _ in scan.scan_checks(Path("/nonexistent"))]
        p = scan.validated_payload([], names)
        self.assertEqual(p["findings_by_check"]["pin_guard_live"], 0)
        self.assertEqual(set(p["findings_by_check"]), set(names))
        self.accepted(*self.event("validated", p))
        p = scan.validated_payload(findings(), names)
        self.assertEqual(p["findings_by_check"]["certs"], 3)
        self.accepted(*self.event("validated", p))

    def test_closed(self):
        self.accepted(*self.event("closed", {"outcome": "success"}))

    def test_incident_from_scan(self):
        f = {"check": "pin_guard_live", "severity": "high", "title": NASTY, "target": NASTY}
        self.accepted(*self.inc(scan.incident_summary(CHG, f)))
        self.accepted(*self.inc(scan.incident_summary(CHG, dict(f, severity="critical")), sev="sev2"))


class FreeTextRefused(Base):
    """Every deviation from the fixed shapes falls back to the normal fence = fail closed without lists."""

    def test_change_new_variants(self):
        self.refused(*self.new(summary=f"daily posture scan {SYNTH}"))
        self.refused(*self.new(reason="weekly scheduled posture scan"))
        self.refused(*self.new(resource="sec.other"))
        self.refused(*self.new(risk="medium"))
        self.refused(*self.new(actor="k8s-engineer"))
        self.refused(*self.new(extra=("--requested-by", "user")))

    def test_old_scan_payload_refused(self):
        """The pre-F5 record (titles/evidence/exception text) is exactly what must not be exempt."""
        old = {"status": "pass", "findings_total": 1, "findings_by_severity": {"low": 1},
               "findings": [{"title": NASTY, "severity": "low", "target": NASTY, "evidence": NASTY}]}
        self.refused(*self.event("validated", old))
        self.refused(*self.event("planned", {"files": [], "rollback": "n/a (read-only)",
                                             "validation_plan": "findings appended as events"}))

    def test_validated_variants(self):
        good = scan.validated_payload(findings())
        bad = []
        p = json.loads(json.dumps(good)); p["note"] = SYNTH; bad.append(p)
        p = json.loads(json.dumps(good)); p["status"] = "fail"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_total"] = True; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_total"] = -1; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_total"] = "3"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_by_severity"][SYNTH] = 1; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_by_check"][SYNTH] = 1; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings_by_check"]["certs"] = 1.5; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["title"] = NASTY; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["evidence"] = SYNTH; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["check"] = SYNTH; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["severity"] = "HIGH"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["fid"] = "abcdef0123456"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["fid"] = "ABCDEF012345"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["fid"] = "abcdef01234\n"; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0]["accepted_risk"] = f"ar-001 {SYNTH}"; bad.append(p)
        p = json.loads(json.dumps(good)); del p["findings"][0]["fid"]; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"][0] = [SYNTH]; bad.append(p)
        p = json.loads(json.dumps(good)); p["findings"] = p["findings"] * 10; bad.append(p)   # > 50
        p = json.loads(json.dumps(good)); p["findings"] = {"0": p["findings"][0]}; bad.append(p)
        for i, b in enumerate(bad):
            with self.subTest(i=i):
                self.refused(*self.event("validated", b))

    def test_validated_wrong_actor_or_chg(self):
        good = scan.validated_payload(findings())
        self.refused(*self.event("validated", good, actor="k8s-engineer"))
        self.refused(*self.event("validated", good, chg=f"chg-2026-12-06-001 {SYNTH}"))
        self.refused(*self.event("validated", good, chg="inc-2026-12-06-001"))

    def test_closed_variants(self):
        self.refused(*self.event("closed", {"outcome": "success", "note": SYNTH}))
        self.refused(*self.event("closed", {"outcome": SYNTH}))
        self.refused(*self.event("closed", {}))
        self.refused(*self.event("executed", {"outcome": "success"}))

    def test_incident_variants(self):
        ok = scan.incident_summary(CHG, {"check": "certs", "severity": "high", "title": "t", "target": "x"})
        self.refused(*self.inc(ok + f" {SYNTH}"))
        self.refused(*self.inc(ok.replace("certs", SYNTH)))
        self.refused(*self.inc(ok.replace("high", "low")))
        self.refused(*self.inc(ok, sev="sev1"))
        self.refused(*self.inc(ok, actor="k8s-engineer"))
        self.refused(*self.inc(NASTY[:80]))
        self.refused("incident", "event", "inc-2026-12-06-001", "mitigated", "--actor", "security-engineer",
                     "--payload-json", json.dumps({"summary": ok}))


class Validator(unittest.TestCase):
    def test_contract_every_check_and_severity(self):
        ops = load_ops()
        self.assertEqual(ops.POSTURE_CHECKS, {n for n, _ in scan.scan_checks(Path("/nonexistent"))},
                         "scan checks and ops/ops POSTURE_CHECKS drifted")
        self.assertEqual(ops.POSTURE_SEVERITIES, set(scan.SEVERITIES))
        evt = {"chg": CHG, "ts": "2026-12-06T03:00:09Z", "event": "validated", "actor": "security-engineer",
               "payload": scan.validated_payload(findings())}
        self.assertTrue(ops.posture_fixed_fields(evt))
        self.assertNotIn(SYNTH, json.dumps(evt))

    def test_never_raises(self):
        ops = load_ops()
        for evt in (None, [], "x", {"actor": "security-engineer"}, {"actor": "security-engineer", "ts": 1},
                    {"chg": CHG, "ts": "2026-12-06T03:00:09Z", "event": "validated", "actor": "security-engineer",
                     "payload": None},
                    {"chg": CHG, "ts": "2026-12-06T03:00:09Z", "event": "validated", "actor": "security-engineer",
                     "payload": {"status": "pass", "findings_total": 0, "findings_by_severity": {},
                                 "findings_by_check": {}, "findings": [{"check": ["unhashable"], "severity": "low",
                                                                        "fid": "0" * 12}]}}):
            self.assertFalse(ops.posture_fixed_fields(evt))


class NonAsciiDigits(Base):
    """C1 (Argus F5 review): \\d must not admit Unicode digits; every id/ts field is refused with one."""
    U3 = "\u0663"   # ARABIC-INDIC DIGIT THREE (str.isdigit() is True)

    def test_validator_refuses(self):
        ops = load_ops()
        good = {"chg": CHG, "ts": "2026-12-06T03:00:09Z", "event": "closed", "actor": "security-engineer",
                "payload": {"outcome": "success"}}
        self.assertTrue(ops.posture_fixed_fields(good))
        for k, v in (("ts", "2026-12-06T03:00:0" + self.U3 + "Z"), ("chg", "chg-2026-12-06-00" + self.U3)):
            with self.subTest(k=k):
                self.assertFalse(ops.posture_fixed_fields(dict(good, **{k: v})))
        inc = {"inc": "inc-2026-12-06-00" + self.U3, "ts": "2026-12-06T03:00:09Z", "event": "opened",
               "actor": "security-engineer", "severity": "sev3",
               "payload": {"summary": f"posture scan {CHG}: certs high finding 0123456789ab"}}
        self.assertFalse(ops.posture_fixed_fields(inc))
        inc = dict(inc, inc="inc-2026-12-06-003")
        self.assertTrue(ops.posture_fixed_fields(inc))
        inc["payload"] = {"summary": f"posture scan chg-2026-12-06-00{self.U3}: certs high finding 0123456789ab"}
        self.assertFalse(ops.posture_fixed_fields(inc))

    def test_cli_refuses(self):
        p = scan.validated_payload(findings())
        p["findings"][0]["accepted_risk"] = "ar-01" + self.U3
        self.refused(*self.event("validated", p))
        self.refused(*self.event("closed", {"outcome": "success"}, chg="chg-2026-12-06-00" + self.U3))
        self.refused(*self.inc(f"posture scan chg-2026-12-06-00{self.U3}: certs high finding 0123456789ab"))
        self.assertIsNone(scan._AR_RE.match("ar-01" + self.U3))


class CommitAndPush(unittest.TestCase):
    """C2 (Argus F5 review): a failed git commit is an unrecorded result -> counted -> scan exit != 0."""

    def fake_run(self, fail):
        def run(cmd, **kw):
            rc = 1 if (len(cmd) > 3 and cmd[3] == fail) else 0
            return subprocess.CompletedProcess(cmd, rc, "", "simulated failure" if rc else "")
        return run

    def go(self, fail, tok="t"):
        with mock.patch.object(scan, "run", side_effect=self.fake_run(fail)), \
             mock.patch.object(scan, "mint_installation_token", return_value=tok), \
             mock.patch.object(scan, "log"):
            return scan.commit_and_push(Path("/nonexistent"), CHG)

    def test_ok(self):
        self.assertEqual(self.go(None), 0)

    def test_commit_fails(self):
        self.assertEqual(self.go("commit"), 1)

    def test_push_fails(self):
        self.assertEqual(self.go("push"), 1)

    def test_no_token(self):
        self.assertEqual(self.go(None, tok=None), 1)

    def test_main_exits_nonzero_on_commit_failure(self):
        with mock.patch.object(scan, "clone", return_value=True), \
             mock.patch.object(scan, "posture_checks_drift", return_value=""), \
             mock.patch.object(scan, "ops_change_new", return_value=CHG), \
             mock.patch.object(scan, "run_checks", return_value=[]), \
             mock.patch.object(scan, "ops_event", return_value=True), \
             mock.patch.object(scan, "post_summary_to_ha"), mock.patch.object(scan, "log"), \
             mock.patch.object(scan, "mint_installation_token", return_value="t"), \
             mock.patch.object(scan, "run", side_effect=self.fake_run("commit")):
            self.assertEqual(scan.main(), 1)
        with mock.patch.object(scan, "clone", return_value=True), \
             mock.patch.object(scan, "posture_checks_drift", return_value=""), \
             mock.patch.object(scan, "ops_change_new", return_value=CHG), \
             mock.patch.object(scan, "run_checks", return_value=[]), \
             mock.patch.object(scan, "ops_event", return_value=True), \
             mock.patch.object(scan, "post_summary_to_ha"), mock.patch.object(scan, "log"), \
             mock.patch.object(scan, "mint_installation_token", return_value="t"), \
             mock.patch.object(scan, "run", side_effect=self.fake_run(None)):
            self.assertEqual(scan.main(), 0)


@unittest.skipUnless((FILTER_DIR / "client_filter.py").is_file(), "client_filter.py not on this host")
class WithListsStillFenced(Base):
    """Lists present (Mini): a free-text record from actor security-engineer with a client term is refused (client)."""

    def test_synthetic_term_refused(self):
        terms = self.t / "terms"; terms.mkdir()
        fam = self.t / "family.txt"; fam.write_text("Zqxfamilyname\n")
        hooks = self.t / "hack/git-hooks"; hooks.mkdir(parents=True)
        (hooks / "owner-allow.txt").write_text("# test\nzqxowner\n")
        code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                "from client_filter import new_key, digest, term_digests, render\n"
                "import os; d = os.path.dirname(sys.argv[2]); h = new_key(); k = bytes.fromhex(h)\n"
                "ds = term_digests([sys.argv[3]], k, org=True) | {digest(['zqxsentinel'], k)}\n"
                "open(os.path.join(d, 'hmac-key'), 'w').write(h + '\\n')\n"
                "open(os.path.join(d, 'sentinel'), 'w').write(digest(['zqxsentinel'], k) + '\\n')\n"
                "open(sys.argv[2], 'w').write(render(ds))\n")
        subprocess.run([sys.executable, "-I", "-c", code, str(FILTER_DIR), str(terms / "client-terms.sha256"), SYNTH],
                       check=True, capture_output=True)
        env = self.env(OPS_LINT_FILTER_DIR=str(FILTER_DIR), OPS_LINT_CLIENT_TERMS=str(terms / "client-terms.sha256"),
                       OPS_LINT_FAMILY_LIST=str(fam))
        old = {"status": "pass", "findings_total": 1, "findings_by_severity": {"low": 1},
               "findings": [{"title": NASTY, "severity": "low"}]}
        r, before = self.ops(*self.event("validated", old), env=env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("(client)", r.stderr)
        self.assertEqual(self.logs(), before)
        r, before = self.ops(*self.event("validated", scan.validated_payload(findings())), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
