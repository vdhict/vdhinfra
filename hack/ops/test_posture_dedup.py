#!/usr/bin/env python3
"""wq-341: posture-scan incident dedup, known-finding baseline, POSTURE_CHECKS drift fail-fast.

    python3 -I hack/ops/test_posture_dedup.py [-v]

Hermetic: synthetic findings only, a temp COPY of ops/ops run the way the scan pod runs it (no client/family lists:
HOME and the filter dir are empty temp dirs), so every write must pass the ops/ops fixed-field exemption. No real
incident log, no gitleaks, no network.
"""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "kubernetes/main/apps/observability/cluster-health/app/scripts"
_DATA = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _DATA.name          # lib.py makes its dirs under DATA_DIR at import time
sys.path.insert(0, str(SCRIPTS))
import ops_security_scan as scan  # noqa: E402

CHG1, CHG2, CHG3 = "chg-2026-12-16-001", "chg-2026-12-16-002", "chg-2026-12-17-001"
# The ops CLI stamps events with the real clock, so D1 must be the real UTC today (the opened event counts as
# "seen" on its own day) and D2 the next day. Hard-coded dates made 3 tests fail from 2026-12-17 on.
_TODAY = dt.datetime.now(dt.timezone.utc).date()
D1, D2 = _TODAY.isoformat(), (_TODAY + dt.timedelta(days=1)).isoformat()


OPS_DATA = ("ops/changes.jsonl", "ops/incidents.jsonl", "ops/cmdb.yaml", "ops/evidence/")


def leak(file="hack/x.sh", rule="generic-api-key", line=7, clone="/tmp/argus-aaaa", end=None):
    return {"Description": "Detected a Generic API Key", "RuleID": rule, "StartLine": line, "EndLine": end or line,
            "File": f"{clone}/{file}", "Fingerprint": f"{clone}/{file}:{rule}:{line}", "Secret": "REDACTED"}


def clone_with(root: Path, name: str, files: dict) -> Path:
    """A fake temp clone holding synthetic files (no real content)."""
    c = root / name
    for rel, text in files.items():
        (c / rel).parent.mkdir(parents=True, exist_ok=True)
        (c / rel).write_text(text)
    return c


def gl(clone="/tmp/argus-aaaa", **kw):
    f = scan.gitleaks_findings([leak(clone=clone, **kw)], Path(clone))[0]
    f["check"] = "gitleaks"
    return f


class Workdir(unittest.TestCase):
    """A fake scan clone: ops/ops copy + empty logs + optional baseline. Writes go through the real CLI."""

    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="posture-dedup."))
        for d in ("ops/locks", "home", "nofilter", "hack/ops"):
            (self.t / d).mkdir(parents=True)
        shutil.copy(ROOT / "ops/ops", self.t / "ops/ops")
        shutil.copy(ROOT / "ops/privacy_redact.py", self.t / "ops/privacy_redact.py")
        shutil.copy(ROOT / "ops/freeze.yaml", self.t / "ops/freeze.yaml")
        shutil.copy(ROOT / "hack/ops/fixtures/ops-cmdb.yaml", self.t / "ops/cmdb.yaml")   # never the live cmdb
        (self.t / "ops/changes.jsonl").write_text("")
        (self.t / "ops/incidents.jsonl").write_text("")
        env = {"HOME": str(self.t / "home"), "OPS_LINT_TEST": "1", "OPS_LINT_FILTER_DIR": str(self.t / "nofilter")}
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()

    def tearDown(self):
        self.envp.stop()
        shutil.move(str(self.t), str(self.t) + ".done")   # no rm (AGR-121); temp dir under $TMPDIR

    def events(self):
        return [json.loads(l) for l in (self.t / "ops/incidents.jsonl").read_text().splitlines() if l.strip()]

    def opened(self):
        return [e for e in self.events() if e["event"] == "opened"]

    def run_scan(self, findings, chg=CHG1, day=D1):
        failed, counts = scan.record_incidents(self.t, chg, [dict(f) for f in findings], today_s=day)
        self.assertEqual(failed, 0, "a write was refused (exemption shape?)")
        return counts

    def baseline(self, *findings, reason="synthetic false positive"):
        doc = {"findings": [{"finding_id": scan.finding_id(f), "check": "gitleaks", "reason": reason}
                            for f in findings]}
        (self.t / scan.BASELINE).write_text(json.dumps(doc))


class StableId(unittest.TestCase):
    def test_gitleaks_id_ignores_temp_clone_dir(self):
        a, b = gl(clone="/tmp/argus-aaaa"), gl(clone="/tmp/argus-zzzz")
        self.assertEqual(scan.finding_id(a), scan.finding_id(b))
        self.assertEqual(a["target"], "hack/x.sh")
        self.assertNotIn("/tmp/argus", a["evidence"])

    def test_gitleaks_id_rule_file_line(self):
        base = scan.finding_id(gl())
        self.assertNotEqual(base, scan.finding_id(gl(line=8)))
        self.assertNotEqual(base, scan.finding_id(gl(rule="private-key")))
        self.assertNotEqual(base, scan.finding_id(gl(file="hack/y.sh")))

    def test_no_secret_text_in_finding(self):
        f = scan.gitleaks_findings([dict(leak(), Match="SYNTHSECRETVALUE", Secret="SYNTHSECRETVALUE")],
                                   Path("/tmp/argus-aaaa"))[0]
        self.assertNotIn("SYNTHSECRETVALUE", json.dumps(f))

    def test_cert_expiry_id_ignores_day_count(self):
        a = {"check": "certs", "key": "expiry|ns/c", "title": "Certificate expires in 6d", "target": "ns/c"}
        self.assertEqual(scan.finding_id(a), scan.finding_id(dict(a, title="Certificate expires in 5d")))

    def test_unkeyed_id_unchanged(self):
        f = {"check": "pin_guard_ci", "title": "pin guard CI: issue #97 open for more than 24h",
             "target": "cluster-wires-pin-guard.yml"}
        self.assertEqual(scan.finding_id(f), "3355c05b9376")   # the id on today's open incidents


class ContentBound(unittest.TestCase):
    """C1 (Argus F1 on 22d071fd): the gitleaks id is bound to the flagged lines, not only rule|file|line."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="posture-c1."))

    def tearDown(self):
        shutil.move(str(self.root), str(self.root) + ".done")   # no rm (AGR-121)

    def fid(self, clone, **kw):
        f = scan.gitleaks_findings([leak(clone=str(clone), **kw)], clone)[0]
        f["check"] = "gitleaks"
        return scan.finding_id(f), f

    def test_same_content_other_clone_same_id(self):
        body = {"hack/x.sh": "a\n" * 6 + "TOKEN=synthvalueone\n"}
        a = self.fid(clone_with(self.root, "argus-aaaa", body))[0]
        b = self.fid(clone_with(self.root, "argus-bbbb", body))[0]
        self.assertEqual(a, b)

    def test_changed_content_same_line_new_id(self):
        a = self.fid(clone_with(self.root, "c1", {"hack/x.sh": "a\n" * 6 + "TOKEN=synthvalueone\n"}))[0]
        b = self.fid(clone_with(self.root, "c2", {"hack/x.sh": "a\n" * 6 + "TOKEN=synthvaluetwo\n"}))[0]
        self.assertNotEqual(a, b)

    def test_span_covers_end_line(self):
        base = "a\n" * 6 + "kind: Secret\ndata:\n  k: v1\n"
        a = self.fid(clone_with(self.root, "m1", {"k.yaml": base}), file="k.yaml", end=9)[0]
        b = self.fid(clone_with(self.root, "m2", {"k.yaml": base.replace("v1", "v2")}), file="k.yaml", end=9)[0]
        self.assertNotEqual(a, b, "a change inside StartLine..EndLine must re-key")

    def test_no_span_text_in_finding(self):
        _, f = self.fid(clone_with(self.root, "n1", {"hack/x.sh": "a\n" * 6 + "TOKEN=synthsecretvalue\n"}))
        self.assertNotIn("synthsecretvalue", json.dumps(f))

    def test_relative_paths_from_source_dot(self):
        c = clone_with(self.root, "rel", {"hack/x.sh": "a\n" * 7})
        for path in ("hack/x.sh", "./hack/x.sh", f"{c}/hack/x.sh"):
            f = scan.gitleaks_findings([dict(leak(), File=path)], c)[0]
            self.assertEqual(f["target"], "hack/x.sh", path)
            self.assertNotEqual(f["key"].rsplit("|", 1)[1], "unreadable", path)

    def test_check_gitleaks_runs_inside_clone(self):
        seen = {}
        def fake_run(cmd, **kw):
            seen.update(cmd=cmd, cwd=kw.get("cwd"))
            return mock.Mock(returncode=1, stdout="", stderr="")
        with mock.patch.object(scan, "run", side_effect=fake_run), mock.patch("builtins.open", side_effect=OSError), \
             mock.patch.object(scan, "log"):
            scan.check_gitleaks(Path("/tmp/argus-zzzz"))
        self.assertEqual(seen["cwd"], "/tmp/argus-zzzz")
        self.assertEqual(seen["cmd"][seen["cmd"].index("--source") + 1], ".")


class Dedup(Workdir):
    def test_same_finding_twice_one_incident(self):
        f = gl()
        self.assertEqual(self.run_scan([f])["new"], 1)
        c = self.run_scan([gl(clone="/tmp/argus-other")], chg=CHG2)   # Job retry, same day, new temp clone
        self.assertEqual((c["new"], c["quiet"]), (0, 1))
        self.assertEqual(len(self.opened()), 1)
        self.assertEqual(len(self.events()), 1, "same day: nothing written on the second run")
        self.assertEqual(self.opened()[0]["payload"]["finding_id"], scan.finding_id(f))

    def test_seen_again_once_per_day(self):
        self.run_scan([gl()])
        self.assertEqual(self.run_scan([gl()], chg=CHG3, day=D2)["seen"], 1)
        self.assertEqual(self.run_scan([gl()], chg=CHG3, day=D2)["quiet"], 1)
        inv = [e for e in self.events() if e["event"] == "investigated"]
        self.assertEqual(len(self.opened()), 1)
        self.assertEqual(len(inv), 1)
        self.assertEqual(inv[0]["payload"], {"seen_again": D2, "finding_id": scan.finding_id(gl()), "scan": CHG3})
        self.assertEqual(inv[0]["inc"], self.opened()[0]["inc"])

    def test_new_finding_opens_one_new(self):
        self.run_scan([gl()])
        c = self.run_scan([gl(), gl(file="hack/new.sh")], chg=CHG2)
        self.assertEqual((c["new"], c["quiet"]), (1, 1))
        self.assertEqual(len(self.opened()), 2)

    def test_same_id_twice_in_one_run(self):
        c = self.run_scan([gl(), gl()])   # gitleaks reports two matches on one line
        self.assertEqual((c["new"], c["dup_run"]), (1, 1))
        self.assertEqual(len(self.opened()), 1)

    def test_baseline_bound_to_content(self):
        """Argus F1 demo: a new value on a baselined line must open an incident, not be suppressed."""
        c1 = clone_with(self.t, "clone1", {"hack/x.sh": "a\n" * 6 + "TOKEN=synthvalueone\n"})
        c2 = clone_with(self.t, "clone2", {"hack/x.sh": "a\n" * 6 + "TOKEN=synthvaluetwo\n"})
        old = scan.gitleaks_findings([leak(clone=str(c1))], c1)[0]
        new = scan.gitleaks_findings([leak(clone=str(c2))], c2)[0]
        old["check"] = new["check"] = "gitleaks"
        self.baseline(old)
        self.assertEqual(self.run_scan([old])["baseline"], 1)
        c = self.run_scan([new], chg=CHG2)
        self.assertEqual((c["baseline"], c["new"]), (0, 1))
        self.assertEqual(len(self.opened()), 1)

    def test_baseline_suppresses(self):
        f = gl()
        self.baseline(f)
        c = self.run_scan([f, gl(file="hack/real.sh")])
        self.assertEqual((c["baseline"], c["new"]), (1, 1))
        self.assertEqual([e["payload"]["finding_id"] for e in self.opened()], [scan.finding_id(gl(file="hack/real.sh"))])

    def test_bad_baseline_suppresses_nothing(self):
        (self.t / scan.BASELINE).write_text("{not json")
        self.assertEqual(self.run_scan([gl()])["new"], 1)
        (self.t / scan.BASELINE).write_text(json.dumps({"findings": [
            {"finding_id": scan.finding_id(gl(file="b.sh")), "check": "gitleaks", "reason": ""},
            {"finding_id": scan.finding_id(gl(file="c.sh")), "check": "certs", "reason": "x"}]}))
        self.assertEqual(scan.load_baseline(self.t), {})

    def test_resolved_incident_reopens(self):
        self.run_scan([gl()])
        inc = self.opened()[0]["inc"]
        with open(self.t / "ops/incidents.jsonl", "a") as fh:
            fh.write(json.dumps({"inc": inc, "ts": "2026-12-16T09:00:00Z", "event": "resolved",
                                 "actor": "k8s-engineer", "payload": {}}) + "\n")
        self.assertEqual(self.run_scan([gl()], chg=CHG3, day=D2)["new"], 1)

    def test_escalation_not_absorbed(self):
        self.run_scan([gl()])
        c = self.run_scan([dict(gl(), severity="critical")], chg=CHG3, day=D2)
        self.assertEqual(c["new"], 1)
        self.assertEqual([e["severity"] for e in self.opened()], ["sev3", "sev2"])

    def test_legacy_summary_and_link_match(self):
        """Pre-wq-341 incidents carry the fid only in the summary; a cleanup link event adds a finding_id."""
        pin = {"check": "pin_guard_ci", "severity": "high", "title": "t", "target": "x"}
        g = gl()
        with open(self.t / "ops/incidents.jsonl", "a") as fh:
            fh.write(json.dumps({"inc": "inc-2026-12-15-001", "ts": "2026-12-15T03:00:00Z", "event": "opened",
                                 "actor": "security-engineer", "severity": "sev3",
                                 "payload": {"summary": scan.incident_summary("chg-2026-12-15-001", pin)}}) + "\n")
            fh.write(json.dumps({"inc": "inc-2026-12-15-002", "ts": "2026-12-15T03:00:00Z", "event": "opened",
                                 "actor": "security-engineer", "severity": "sev3",
                                 "payload": {"summary": "posture scan chg-2026-12-15-001: gitleaks high finding "
                                                        "0123456789ab"}}) + "\n")
            fh.write(json.dumps({"inc": "inc-2026-12-15-002", "ts": "2026-12-16T09:00:00Z", "event": "investigated",
                                 "actor": "k8s-engineer", "payload": {"finding_id": scan.finding_id(g),
                                                                       "note": "wq-341 link"}}) + "\n")
        c = self.run_scan([pin, g])
        self.assertEqual((c["new"], c["seen"]), (0, 2))
        self.assertEqual(len(self.opened()), 2)

    def test_decision_is_pure(self):
        idx = scan.open_incident_index("")
        self.assertEqual(scan.incident_action(gl(), idx, {}, D1, set()), ("new", None))


class Exemption(Workdir):
    """The new shapes pass the fence without lists; any variant still fails closed."""

    def cli(self, *args):
        import subprocess
        return subprocess.run([sys.executable, "-I", str(self.t / "ops/ops"), *args], capture_output=True,
                              text=True, timeout=30)

    def test_shapes(self):
        f = dict(gl(), severity="high")
        fid = scan.finding_id(f)
        summ = scan.incident_summary(CHG1, f)
        self.assertEqual(self.cli("incident", "new", "sev3", "--actor", "security-engineer", "--summary", summ,
                                  "--finding-id", fid).returncode, 0)
        before = (self.t / "ops/incidents.jsonl").read_bytes()
        for bad in ("0" * 12, "XYZ", fid + "0"):
            r = self.cli("incident", "new", "sev3", "--actor", "security-engineer", "--summary", summ,
                         "--finding-id", bad)
            self.assertNotEqual(r.returncode, 0, bad)
        ok = {"seen_again": D2, "finding_id": fid, "scan": CHG3}
        for bad in (dict(ok, note="free text"), dict(ok, seen_again="tomorrow"), dict(ok, scan="free text"),
                    {"note": "seen again 2026-12-17"}):
            r = self.cli("incident", "event", "inc-2026-12-16-001", "investigated", "--actor", "security-engineer",
                         "--payload-json", json.dumps(bad))
            self.assertNotEqual(r.returncode, 0, bad)
        r = self.cli("incident", "event", "inc-2026-12-16-001", "resolved", "--actor", "security-engineer",
                     "--payload-json", json.dumps({"finding_id": fid}))
        self.assertNotEqual(r.returncode, 0, "only investigated is exempt")
        self.assertEqual((self.t / "ops/incidents.jsonl").read_bytes(), before, "log changed after refusal")
        self.assertEqual(self.cli("incident", "event", "inc-2026-12-16-001", "investigated", "--actor",
                                  "security-engineer", "--payload-json", json.dumps(ok)).returncode, 0)


class Drift(Workdir):
    def test_in_sync(self):
        self.assertEqual(scan.posture_checks_drift(self.t), "")

    def test_missing_check_fails_fast(self):
        p = self.t / "ops/ops"
        s = p.read_text()
        self.assertIn('"forge_push_audit", "forge_inventory",', s)
        p.write_text(s.replace('"forge_push_audit", "forge_inventory",', '"forge_push_audit",', 1))
        why = scan.posture_checks_drift(self.t)
        self.assertIn("forge_inventory", why)
        self.assertIn("POSTURE_CHECKS", why)

    def test_unreadable_ops_fails_fast(self):
        (self.t / "ops/ops").write_text("raise SystemExit(3)\n")
        self.assertIn("cannot read", scan.posture_checks_drift(self.t))


class BaselineFile(unittest.TestCase):
    def test_repo_baseline_valid(self):
        doc = json.loads((ROOT / scan.BASELINE).read_text())
        ids = [e["finding_id"] for e in doc["findings"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(scan.load_baseline(ROOT)), set(ids), "an entry would be ignored")
        for e in doc["findings"]:
            self.assertEqual(set(e), {"finding_id", "check", "rule", "file", "line", "end_line", "span", "reason"})
            key = {"check": "gitleaks", "key": f"{e['rule']}|{e['file']}|{e['line']}|{e['span']}"}
            self.assertEqual(scan.finding_id(key), e["finding_id"], e["file"])
            if e["file"].startswith(OPS_DATA) and not (ROOT / e["file"]).exists():
                continue                               # the ops data left this repo: nothing here to compare
            # bound to the content on this branch: the span hash still matches the file as committed
            self.assertEqual(scan.gitleaks_span_hash(ROOT, e["file"], e["line"], e["end_line"]), e["span"], e["file"])


if __name__ == "__main__":
    unittest.main()
