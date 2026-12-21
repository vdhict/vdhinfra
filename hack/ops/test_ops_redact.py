#!/usr/bin/env python3
"""tsk-2026-12-21-118: the ops log of this PUBLIC repo never takes a raw MAC or public IP.

    python3 -I hack/ops/test_ops_redact.py [-v]

1. ops/ops append_event redacts on write (changes and incidents), nested values and keys too.
2. `ops redact` filters stdin and files.
3. The module is idempotent and leaves private, example and version-like numbers alone.
4. Tree check: ops/changes.jsonl, ops/incidents.jsonl, ops/cmdb.yaml and ops/evidence/ hold no identifier now.
Values are built at runtime so this file holds no literal address.
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "ops" / "ops"
sys.path.insert(0, str(ROOT / "ops"))
import privacy_redact as pr  # noqa: E402

MAC = ":".join(["3c", "22", "fb", "12", "34", "56"])
PUB4 = ".".join(["93", "184", "216", "34"])
PRIV4 = ".".join(["172", "16", "2", "10"])
PUB6 = "2a02:" + "1234:5678::1"


def load_ops():
    loader = importlib.machinery.SourceFileLoader("ops_cli_redact", str(OPS))
    spec = importlib.util.spec_from_loader("ops_cli_redact", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Redact(unittest.TestCase):
    def test_text(self):
        t, n = pr.redact_text(f"AP {MAC} at {PUB4} and {PUB6}, lan {PRIV4}, dash {MAC.replace(':', '-')}")
        self.assertEqual(n, 4)
        self.assertEqual(pr.kinds_in_line(t), [])
        self.assertIn(PRIV4, t)
        self.assertIn("[mac-redacted]", t)

    def test_idempotent_and_clean_text(self):
        t, _ = pr.redact_text(f"x {MAC}")
        self.assertEqual(pr.redact_text(t), (t, 0))
        for clean in ("version 1.2.3.4", "tag v10.1.2.3", f"lan {PRIV4}", "resolver 1.1.1.1", "00:11:22:33:44:55"):
            self.assertEqual(pr.redact_text(clean)[1], 0, clean)

    def test_obj_values_and_keys(self):
        o, n = pr.redact_obj({"a": [f"mac {MAC}", {"k": PUB4}], f"key {MAC}": 5, "n": 3})
        self.assertEqual(n, 3)
        self.assertNotIn(MAC, json.dumps(o))
        self.assertNotIn(PUB4, json.dumps(o))
        self.assertEqual(o["n"], 3)


class OpsWrite(unittest.TestCase):
    def test_append_event_redacts_changes_and_incidents(self):
        ops = load_ops()
        with tempfile.TemporaryDirectory() as d:
            for name in ("changes.jsonl", "incidents.jsonl"):
                log = Path(d) / name
                ops.append_event(log, {"chg": "chg-2026-12-21-001", "ts": "2026-12-21T00:00:00Z", "event": "requested",
                                       "actor": "infra-ops", "payload": {"summary": f"AP {MAC} on {PUB4}",
                                                                          "list": [PUB6]}})
                text = log.read_text()
                self.assertEqual(pr.kinds_in_line(text), [], name)
                self.assertEqual(json.loads(text)["payload"]["summary"], "AP [mac-redacted] on [ip-redacted]")

    def test_fixed_field_posture_event_does_not_need_the_module(self):
        ops = load_ops()
        calls = []
        ops._redactor = lambda: calls.append(1)
        evt = {"chg": "chg-2026-12-21-001", "ts": "2026-12-21T00:00:00Z", "event": "executed", "actor": "security-engineer"}
        with mock_posture(ops, True), tempfile.TemporaryDirectory() as d:
            ops.append_event(Path(d) / "c.jsonl", evt)
        self.assertEqual(calls, [])

    def test_cli_filter(self):
        out = subprocess.run([sys.executable, "-I", str(OPS), "redact"], input=f"a {MAC} b {PUB4}\n",
                             capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout, "a [mac-redacted] b [ip-redacted]\n")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "e.txt"
            f.write_text(f"x {MAC}\n")
            subprocess.run([sys.executable, "-I", str(OPS), "redact", "--in-place", str(f)], check=True,
                           capture_output=True, text=True)
            self.assertEqual(f.read_text(), "x [mac-redacted]\n")


class mock_posture:
    def __init__(self, ops, value):
        self.ops, self.value = ops, value

    def __enter__(self):
        self.old = self.ops.posture_fixed_fields
        self.ops.posture_fixed_fields = lambda evt: self.value

    def __exit__(self, *a):
        self.ops.posture_fixed_fields = self.old


class Tree(unittest.TestCase):
    def test_ops_tree_has_no_identifier(self):
        # The one check that reads the published files on purpose. A file that is no longer in the repo has nothing to
        # check, so this stays valid when the logs move to the private data repo.
        files = [p for n in ("changes.jsonl", "incidents.jsonl", "cmdb.yaml") if (p := ROOT / "ops" / n).exists()]
        files += [p for p in (ROOT / "ops/evidence").rglob("*") if p.is_file()]
        bad = []
        for p in files:
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for i, line in enumerate(text.split("\n"), 1):
                for kind in pr.kinds_in_line(line):
                    bad.append(f"{p.relative_to(ROOT)}:{i}: {kind}")   # file, line, kind: never the value
        self.assertEqual(bad, [], "\n".join(bad[:50]))


if __name__ == "__main__":
    unittest.main()
