"""tsk-2026-11-13-108: run the one-off measurement against a made-up profile 4 volume and bundle."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "meting", ROOT / "kubernetes/main/apps/family-ai/teamtest/profiel4-meting/meting.py")
meting = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(meting)

SECRET = "SECRET_TEXT"
CONFIG = 'platform_toolsets:\n  api_server:\n    - "web"\n    - "memory"\nskills:\n  disabled:\n    - "microsoft-office"\n'
FILES = {"config.yaml": CONFIG, "SOUL.md": SECRET, "plugins/webeerlijk/__init__.py": SECRET}


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Meting(unittest.TestCase):
    def run_case(self, change=None):
        with tempfile.TemporaryDirectory() as tmp:
            data, bundle, library = (Path(tmp) / n for n in ("data", "bundle", "library"))
            for name, text in FILES.items():
                put(data / name, text)
            for root in (library, data / "skills"):
                put(root / "productivity/notes/SKILL.md", SECRET)
            bundle.mkdir()
            with tarfile.open(bundle / "bundle.tar.gz", "w:gz") as tar:
                for name, text in FILES.items():
                    info = tarfile.TarInfo("./" + name)
                    info.size = len(text.encode())
                    tar.addfile(info, io.BytesIO(text.encode()))
            digest = hashlib.sha256((bundle / "bundle.tar.gz").read_bytes()).hexdigest()
            put(bundle / "bundle.tar.gz.sha256", digest + "  bundle.tar.gz\n")
            if change:
                change(data)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = meting.main(str(data), str(bundle), str(library))
        text = out.getvalue()
        self.assertNotIn(SECRET, text)
        self.assertNotIn(tmp, text)
        rows = {}
        for line in text.splitlines():
            row = json.loads(line)
            self.assertTrue(line.startswith('{"probe_'))
            for word in row["probe_run"].values():
                self.assertRegex(word, re.compile(r"\A[A-Za-z][A-Za-z0-9_]{0,39}\Z"))
            rows[row["probe_run"]["result"]] = (row["probe_run"]["class"], row["probe_exit"])
        return rc, rows

    def test_green(self):
        rc, rows = self.run_case()
        self.assertEqual((rc, rows["measurement"]), (0, ("green", 0)))
        self.assertEqual(rows["toolsets_found"], ("ok", 2))
        self.assertEqual(rows["plugin_files_expected"], ("count", 1))
        self.assertEqual(rows["office_skill"], ("absent", 0))

    def test_extra_mobile_plugin_is_red(self):
        rc, rows = self.run_case(lambda d: put(d / "plugins/mobile_x/__init__.py", SECRET))
        self.assertEqual(rc, 1)
        self.assertEqual(rows["mobile_entries"][0], "red")
        self.assertEqual(rows["plugin_files_extra"], ("red", 1))

    def test_changed_plugin_is_red(self):
        rc, rows = self.run_case(lambda d: put(d / "plugins/webeerlijk/__init__.py", "other"))
        self.assertEqual((rc, rows["plugin_files_changed"]), (1, ("red", 1)))

    def test_forbidden_toolset_and_office_skill_are_red(self):
        def change(data):
            put(data / "config.yaml", "platform_toolsets:\n  api_server:\n    - terminal\n")
            put(data / "skills/productivity/microsoft-office/SKILL.md", SECRET)
        rc, rows = self.run_case(change)
        self.assertEqual(rc, 1)
        self.assertEqual(rows["toolsets_forbidden"], ("red", 1))
        self.assertEqual(rows["office_skill"], ("red", 0))

    def test_error_gives_type_only(self):
        rc, rows = self.run_case(lambda d: os.remove(d / "config.yaml"))
        self.assertEqual((rc, rows["config_error"][0]), (1, "FileNotFoundError"))


if __name__ == "__main__":
    unittest.main()
