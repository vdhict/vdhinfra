#!/usr/bin/env python3
"""Offline test for components/start-robust/fix-owner.sh (tsk-2026-12-22-913).

    python3 -I hack/family-ai/test_fix_owner.py [-v]

A root-owned file in the plugin dir cannot be made without root, so "another owner" is simulated with another GROUP
the test user belongs to: fix-owner is told the target gid is the user's own group, the planted files carry a second
group. Detection and chown are the real find and chown. Skipped when the user has only one group.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SH = ROOT / "kubernetes/main/apps/family-ai/hermes/components/start-robust/fix-owner.sh"
KUST = ROOT / "kubernetes/main/apps/family-ai/hermes/components/start-robust/kustomization.yaml"
OTHER = [g for g in os.getgroups() if g != os.getgid()]


@unittest.skipUnless(OTHER, "user has no second group to simulate another owner")
class FixOwner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def plant(self, rel, gid):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
        os.chown(p, -1, gid)
        return p

    def run_fix(self):
        env = {"PATH": os.environ["PATH"], "FIX_OWNER_DATA": str(self.d),
               "FIX_OWNER_UID": str(os.getuid()), "FIX_OWNER_GID": str(os.getgid())}
        r = subprocess.run(["/bin/sh", str(SH)], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def gid(self, rel):
        return os.lstat(self.d / rel).st_gid

    def test_foreign_files_in_plugin_dirs_are_repaired(self):
        foreign = [
            "plugins/webeerlijk/__pycache__/__init__.cpython-311.pyc",
            ".plugins.old/webeerlijk/__pycache__/x.pyc",
            ".plugins.new/webeerlijk/__pycache__/x.pyc",
            "installs/a/.install.lock",
        ]
        for rel in foreign:
            self.plant(rel, OTHER[0])
        os.chown(self.d / "plugins/webeerlijk/__pycache__", -1, OTHER[0])
        out = self.run_fix()
        for rel in foreign:
            self.assertEqual(self.gid(rel), os.getgid(), rel)
        self.assertEqual(self.gid("plugins/webeerlijk/__pycache__"), os.getgid())
        self.assertIn("files given back", out)
        # clean start: nothing foreign left, so seed-once's rm -rf / mv sequence of the plugin dirs runs through
        left = subprocess.run(["find", str(self.d), "!", "-gid", str(os.getgid())], capture_output=True, text=True)
        self.assertEqual(left.stdout.strip(), "")
        for sub in (".plugins.new", ".plugins.old"):
            r = subprocess.run(["rm", "-rf", str(self.d / sub)])
            self.assertEqual(r.returncode, 0)
            self.assertFalse((self.d / sub).exists())

    def test_lock_sweep_outside_installs(self):
        self.plant("state/x.lock", OTHER[0])
        self.run_fix()
        self.assertEqual(self.gid("state/x.lock"), os.getgid())

    def test_other_dirs_are_left_alone(self):
        self.plant("memories/m.md", OTHER[0])
        self.plant("sessions/s.json", OTHER[0])
        self.run_fix()
        self.assertEqual(self.gid("memories/m.md"), OTHER[0])
        self.assertEqual(self.gid("sessions/s.json"), OTHER[0])

    def test_symlink_plugin_dir_is_not_followed(self):
        outside = Path(self.tmp.name + "-outside")
        outside.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        f = outside / "f"
        f.write_text("x")
        os.chown(f, -1, OTHER[0])
        (self.d / "plugins").symlink_to(outside)
        self.run_fix()
        self.assertEqual(os.lstat(f).st_gid, OTHER[0])

    def test_empty_data_dir_is_fine(self):
        self.assertIn("files given back to", self.run_fix())

    def test_component_sets_bytecode_env(self):
        code = [l for l in KUST.read_text().splitlines() if not l.strip().startswith("#")]
        self.assertTrue(any("name: PYTHONDONTWRITEBYTECODE" in l for l in code))


if __name__ == "__main__":
    unittest.main()
