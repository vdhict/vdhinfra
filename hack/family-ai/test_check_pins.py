import hashlib
import json
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # runs from the repo root too
from check_pins import CLOUD, fitting, problems, repin


def pins(key, text):
    return {key + "_sha256": hashlib.sha256(text.encode()).hexdigest(), key + "_chars": len(text)}


class CheckPins(unittest.TestCase):
    def profile(self, soul="local text\n", cloud="cloud text\n", settings=None):
        d = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (d / CLOUD).mkdir(parents=True)
        (d / "SOUL.md").write_text(soul, encoding="utf-8")
        if cloud is not None:
            (d / CLOUD / "cloud-SOUL.md").write_text(cloud, encoding="utf-8")
        good = {**pins("soul", "local text"), **pins("cloud_soul", "cloud text")}
        (d / CLOUD / "settings.json").write_text(json.dumps(good if settings is None else settings), encoding="utf-8")
        return d

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_fitting_pins_pass(self):
        self.assertEqual(problems(self.profile()), ["deliberately broken pin test, reverted in the next commit"])

    def test_repin_stripped_text(self):
        d = self.profile()
        settings = d / CLOUD / "settings.json"
        data = {**json.loads(settings.read_text()), "extra": {"label": "é"}}
        settings.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n")
        keys = fitting(d)
        self.assertEqual(keys, {"soul", "cloud_soul"})
        (d / "SOUL.md").write_text("  café\n")
        (d / CLOUD / "cloud-SOUL.md").write_text("\nnew cloud  ")
        self.assertTrue(repin(d, keys))
        data.update(pins("soul", "café"))
        data.update(pins("cloud_soul", "new cloud"))
        self.assertEqual(settings.read_text(), json.dumps(data, indent=4, ensure_ascii=False) + "\n")
        self.assertEqual(problems(d), [])

    def test_stale_pin_stays_stale(self):
        d = self.profile(soul="stale")
        keys = fitting(d)
        self.assertEqual(keys, {"cloud_soul"})
        (d / "SOUL.md").write_text("changed")
        (d / CLOUD / "cloud-SOUL.md").write_text("changed")
        self.assertTrue(repin(d, keys))
        self.assertEqual(fitting(d), {"cloud_soul"})
        self.assertEqual(len(problems(d)), 1)

    def test_no_settings(self):
        d = self.profile()
        settings = d / CLOUD / "settings.json"
        settings.unlink()
        self.assertEqual(fitting(d), set())
        self.assertFalse(repin(d, {"soul"}))
        self.assertFalse(settings.exists())

    def test_unchanged_does_not_write(self):
        d = self.profile()
        settings = d / CLOUD / "settings.json"
        settings.write_text(settings.read_text() + "  \n")
        before = settings.stat().st_mtime_ns
        self.assertFalse(repin(d, fitting(d)))
        self.assertEqual(settings.stat().st_mtime_ns, before)

    def run_edit(self, d):
        here = Path(__file__).resolve().parent
        root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        scripts = root / "hack/family-ai"
        scripts.mkdir(parents=True)
        (scripts / "check_pins.py").write_bytes((here / "check_pins.py").read_bytes())
        build = scripts / "build-bundle.sh"
        build.write_text("""#!/bin/bash
set -eu
cd "$2"
shasum -a 256 -c SHA256SUMS >/dev/null
echo "$ALLOW_BUNDLE_CHANGE"
""")
        build.chmod(0o700)
        profile = root / "deliv/profiel-test-kind"
        profile.parent.mkdir()
        d.rename(profile)
        (profile / "config.yaml").write_text("")
        script = (here / "vangnet-uit-bundle.sh").read_text()
        tail = script[script.index('D="$TMP/deliv/'):]
        result = subprocess.run(["bash", "-c", 'set -euo pipefail\nTMP=$1 ROOT=$1 N=test-kind GEZIN=1 WEB=0\n' + tail,
                                 "bash", str(root)], capture_output=True, text=True)
        self.assertFalse(list(root.rglob("__pycache__")))
        return profile, result

    def test_edit_allows_settings_only_on_change(self):
        soul = ("keep\n6. Gebruik in zo'n gesprek nooit de knop gedragslog.\n"
                "Vraagt hij iets te vergeten, gebruik dan de knop vergeet x\ny\n"
                "Weekoverzicht (gedragslog) noteer dan niets.\n")
        cloud = "vergeet dit"
        d = self.profile(soul, cloud, {**pins("soul", soul.strip()), **pins("cloud_soul", cloud)})
        d, result = self.run_edit(d)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(problems(d), [])
        self.assertEqual(result.stdout.splitlines()[-1], "config.yaml SOUL.md " + CLOUD + "/settings.json")
        _, result = self.run_edit(d)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "config.yaml SOUL.md")

    def test_cloud_tool_refused_without_disclosing_text(self):
        d = self.profile()
        for tool in ("gedragslog", "knop vergeet", "veiligheidssignaal", "hulp_tonen"):
            text = "private " + tool
            (d / CLOUD / "cloud-SOUL.md").write_text(text)
            d, result = self.run_edit(d)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cloud-SOUL.md", result.stderr)
            self.assertNotIn("private", result.stderr + result.stdout)
            self.assertEqual((d / CLOUD / "cloud-SOUL.md").read_text(), text)

    def test_changed_soul_is_red(self):
        self.assertEqual(len(problems(self.profile(soul="local text, edited\n"))), 1)

    def test_changed_cloud_soul_is_red(self):
        self.assertEqual(len(problems(self.profile(cloud="cloud text, edited\n"))), 1)

    def test_missing_cloud_soul_is_red(self):
        self.assertEqual(len(problems(self.profile(cloud=None))), 1)

    def test_cloud_soul_without_pin_is_red(self):
        self.assertEqual(len(problems(self.profile(settings=pins("soul", "local text")))), 1)

    def test_profile_without_cloud_passes(self):
        self.assertEqual(problems(self.tmp.name), [])


if __name__ == "__main__":
    unittest.main()
