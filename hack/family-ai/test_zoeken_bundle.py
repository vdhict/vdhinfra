#!/usr/bin/env python3
"""Offline tests for hack/family-ai/zoeken-bundle.sh profile handling (no decryption, synthetic data only).

    python3 -I hack/family-ai/test_zoeken_bundle.py [-v]

The script runs in a temp git repo with a fake `sops` first on PATH (it prints a made-up bundle) and a stub
build-bundle.sh that records its arguments. Profiles 1 and 4 must behave as before, `test` is accepted, others refused.
"""
import base64
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INST = {"filter": False, "namen": ["x"]}
NEW = {"webzoek": True, "kind": False, "blok_termen": ["a"], "filter": True}
FAKE_SOPS = """#!/bin/sh
echo "$@" >> "$FAKE_SOPS_LOG"
cat "$FAKE_SOPS_BUNDLE"
"""
STUB_BUILD = """#!/bin/sh
echo "build $1" > "$STUB_LOG"
"""


def bundle_json():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in (("plugins/webeerlijk/__init__.py", b"old\n"),
                           ("plugins/webeerlijk/instellingen.json", json.dumps(INST).encode()),
                           ("config.yaml", b"c: 1\n")):
            i = tarfile.TarInfo(name); i.size = len(data); t.addfile(i, io.BytesIO(data))
    return json.dumps({"data": {"bundle.tar.gz": base64.b64encode(buf.getvalue()).decode()}})


class Zoeken(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.repo = t / "repo"; fam = self.repo / "hack/family-ai"; fam.mkdir(parents=True)
        shutil.copy(HERE / "lib.sh", fam / "lib.sh")
        shutil.copy(HERE / "zoeken-bundle.sh", fam / "zoeken-bundle.sh")
        (fam / "build-bundle.sh").write_text(STUB_BUILD); (fam / "build-bundle.sh").chmod(0o755)
        for n in ("1", "4", "test", "2"):
            d = self.repo / f"kubernetes/main/apps/family-ai/hermes/profiel-{n}"; d.mkdir(parents=True)
            (d / "bundle.sops.yaml").write_text("fake\n")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.bin = t / "bin"; self.bin.mkdir()
        (self.bin / "sops").write_text(FAKE_SOPS); (self.bin / "sops").chmod(0o755)
        (t / "bundle.json").write_text(bundle_json())
        r = t / "dist/profiel-1/plugins/webeerlijk"; r.mkdir(parents=True)
        (r / "__init__.py").write_text("new\n"); (r / "instellingen.json").write_text(json.dumps(NEW))
        self.dist = t / "dist"; self.log = t / "sops.log"; self.stub = t / "stub.log"
        self.env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_SOPS_LOG=str(self.log),
                        FAKE_SOPS_BUNDLE=str(t / "bundle.json"), STUB_LOG=str(self.stub))

    def run_script(self, *args):
        return subprocess.run(["bash", str(self.repo / "hack/family-ai/zoeken-bundle.sh"), *args],
                              cwd=self.repo, env=self.env, capture_output=True, text=True)

    def test_profiles_1_4_test_build(self):
        for n in ("1", "4", "test"):
            with self.subTest(profile=n):
                self.stub.unlink(missing_ok=True)
                r = self.run_script(n, str(self.dist))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("keys added webzoek,kind,blok_termen", r.stdout)
                self.assertEqual(self.stub.read_text().strip(), f"build {n}")
                self.assertIn(f"profiel-{n}/bundle.sops.yaml", self.log.read_text())

    def test_report_mode(self):
        for n in ("1", "4", "test"):
            with self.subTest(profile=n):
                r = self.run_script(n, str(self.dist), "report")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("differs: plugins/webeerlijk/__init__.py", r.stdout)
                self.assertIn("only-live: config.yaml", r.stdout)

    def test_other_profiles_refused(self):
        for n in ("2", "3", "test-kind", ""):
            with self.subTest(profile=n):
                self.log.unlink(missing_ok=True)
                r = self.run_script(n, str(self.dist))
                self.assertEqual(r.returncode, 1)
                self.assertIn("<1|4|test> <render-dist>", r.stderr)
                self.assertFalse(self.log.exists(), "sops must not be called")


if __name__ == "__main__":
    unittest.main()
