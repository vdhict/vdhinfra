"""Tests for gitleaks-judged-check.py on a throwaway repo with synthetic secrets built at run time (nothing real).
Proves: a judged hit stays quiet, a NEW hit fires (also a new hit in the allowlisted deploy-keys.json), the
deploy-keys token_name line shape stays quiet when its line moves.
Run: python3 hack/ci/test_gitleaks_judged_check.py     (needs gitleaks; GITLEAKS_CMD or GITLEAKS_IMAGE as in the check)"""
import hashlib
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[0].parent
spec = importlib.util.spec_from_file_location("gjc", HERE / "gitleaks-judged-check.py")
gjc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gjc)
scan = gjc.scan


def fake(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:40]


def leak(seed: str) -> str:
    return 'api_key = "%s"\n' % fake(seed)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        shutil.copy(ROOT / ".gitleaks.toml", self.repo / ".gitleaks.toml")
        (self.repo / "hack/ops/forge-push").mkdir(parents=True)
        (self.repo / "hack/ops").mkdir(exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_check(self):
        report = gjc.run_gitleaks(self.repo)
        self.assertIsNotNone(report, "gitleaks did not run")
        return gjc.unjudged(self.repo, report)

    def baseline_for_current(self, reason="synthetic test fixture"):
        report = gjc.run_gitleaks(self.repo)
        entries = []
        for f in scan.gitleaks_findings(report, self.repo):
            f["check"] = "gitleaks"
            entries.append({"finding_id": scan.finding_id(f), "check": "gitleaks", "reason": reason})
        self.write("hack/ops/posture-baseline.json", json.dumps({"about": "t", "findings": entries}))
        return len(entries)

    def test_fixture_fires_without_baseline(self):
        self.write("src/a.py", leak("one"))
        total, new = self.run_check()
        self.assertEqual((total, len(new)), (1, 1), "the synthetic secret must be detected, or the tests prove nothing")

    def test_judged_hit_is_quiet_new_hit_fires(self):
        self.write("src/a.py", leak("one"))
        self.assertEqual(self.baseline_for_current(), 1)
        total, new = self.run_check()
        self.assertEqual((total, len(new)), (1, 0), "a judged hit must stay quiet")
        self.write("src/b.py", leak("two"))
        total, new = self.run_check()
        self.assertEqual((total, len(new)), (2, 1), "a NEW hit must fire")
        self.assertIn("src/b.py", new[0]["key"])

    def test_new_value_on_a_judged_line_fires(self):
        self.write("src/a.py", leak("one"))
        self.baseline_for_current()
        self.write("src/a.py", leak("three"))
        _, new = self.run_check()
        self.assertEqual(len(new), 1, "the id is bound to the line content: a new value is a new finding")

    def test_moved_judged_line_fires_in_ci_not_at_night(self):
        self.write("src/a.py", leak("one"))
        self.baseline_for_current()
        self.write("src/a.py", "# comment\n" + leak("one"))
        _, new = self.run_check()
        self.assertEqual(len(new), 1, "a moved line is a new id: the PR check must say so before 04:00 does")

    def test_token_name_line_in_deploy_keys_stays_quiet_when_it_moves(self):
        name = fake("name") + "-" + fake("x")[:10]
        body = '[\n  {\n    "token_name": "%s",\n    "x": 1\n  }\n]\n' % name
        self.write("hack/ops/forge-push/deploy-keys.json", body)
        self.assertEqual(self.run_check()[1], [])
        self.write("hack/ops/forge-push/deploy-keys.json", '[\n  {"note": "moved"},\n' + body[2:])
        self.assertEqual(self.run_check()[1], [])

    def test_other_leak_in_deploy_keys_file_still_fires(self):
        self.write("hack/ops/forge-push/deploy-keys.json", '{\n  "api_key": "%s"\n}\n' % fake("four"))
        total, new = self.run_check()
        self.assertEqual(len(new), 1)

    def test_token_name_line_elsewhere_still_fires(self):
        self.write("hack/ops/other.json", '{\n  "token_name": "%s"\n}\n' % fake("five"))
        _, new = self.run_check()
        self.assertEqual(len(new), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
