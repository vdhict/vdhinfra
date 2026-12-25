"""profiel4-config-bundle.sh on made-up input only: fake repo, fake sops, fake build-bundle.sh (no key, no real bundle)."""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from profiel4_config_patch import Stop, patch  # noqa: E402

CFG = 'model:\n  default: "nep-geheim"\nskills:\n  disabled:\n    - "aaa"\n    - "bbb"\n  other: 1\nplugins:\n  enabled:\n    - "x"\n'


class Patch(unittest.TestCase):
    def test_only_adds_two_lines_and_is_stable(self):
        new, key, skill = patch(CFG)
        self.assertEqual((key, skill), (False, False))
        added = ['    - "microsoft-office"', '_default_plugins_installed: ["hermes-mobile-app-connector"]']
        rest = new.split("\n")
        for line in added:
            rest.remove(line)
        self.assertEqual("\n".join(rest), CFG)
        self.assertIn('    - "bbb"\n    - "microsoft-office"\n  other: 1', new)
        self.assertEqual(patch(new), (new, True, True))

    def test_missing_or_odd_anchor_stops(self):
        for bad in ("model: 1\n", CFG.replace("  disabled:", "  uit:"), CFG + "skills:\n  disabled:\n    - a\n",
                    CFG.replace('    - "bbb"', "    - {a: 1}"), CFG + "_default_plugins_installed: []\n"):
            with self.assertRaises(Stop):
                patch(bad)


class Script(unittest.TestCase):
    def run_script(self, config):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp, "repo")
            fam = repo / "hack/family-ai"
            live = repo / "kubernetes/main/apps/family-ai/hermes/profiel-4"
            fam.mkdir(parents=True)
            live.mkdir(parents=True)
            for name in ("profiel4-config-bundle.sh", "profiel4_config_patch.py", "lib.sh"):
                shutil.copy(HERE / name, fam / name)
            (fam / "build-bundle.sh").write_text('echo "stub-build $1 allow=$ALLOW_BUNDLE_CHANGE vangnet=${VANGNET_AAN:-uit}"\n')
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as t:
                info = tarfile.TarInfo("config.yaml")
                info.size = len(config.encode())
                t.addfile(info, io.BytesIO(config.encode()))
            (live / "bundle.sops.yaml").write_text(json.dumps({"data": {"bundle.tar.gz": base64.b64encode(buf.getvalue()).decode()}}))
            fake = Path(tmp, "bin")
            fake.mkdir()
            (fake / "sops").write_text('#!/bin/sh\nfor a; do f=$a; done\ncat "$f"\n')
            (fake / "sops").chmod(0o700)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            env = dict(os.environ, PATH="%s:%s" % (fake, os.environ["PATH"]), VANGNET_AAN="1")
            return subprocess.run(["bash", str(fam / "profiel4-config-bundle.sh")], cwd=tmp, env=env,
                                  capture_output=True, text=True)

    def test_builds_with_only_config_allowed(self):
        r = self.run_script(CFG)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stub-build 4 allow=config.yaml vangnet=uit", r.stdout)
        self.assertNotIn("nep-geheim", r.stdout + r.stderr)

    def test_both_live_builds_nothing(self):
        r = self.run_script(patch(CFG)[0])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("gebouwd: nee", r.stdout)
        self.assertNotIn("stub-build", r.stdout)

    def test_bad_anchor_builds_nothing(self):
        r = self.run_script('model: "nep-geheim"\n')
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("stub-build", r.stdout)
        self.assertNotIn("nep-geheim", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
