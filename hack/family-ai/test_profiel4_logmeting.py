"""tsk-2026-11-13-108: run the one-off log measurement against a made-up profile 4 volume and bundle."""
import contextlib
import importlib.util
import io
import json
import re
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "logmeting", ROOT / "kubernetes/main/apps/family-ai/teamtest/profiel4-logmeting/meting.py")
meting = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(meting)

SECRET = "SECRET_TEXT"
FILES = {"config.yaml": 'platform_toolsets:\n  api_server:\n    - "web"\n    - "memory"\n', "SOUL.md": SECRET}
CLEAN = f"2026-12-20 10:00:00,1 INFO x: conversation turn msg='{SECRET}'\n2026-12-26 01:00:00,1 WARNING x: {SECRET} msg=''\n"


class Logmeting(unittest.TestCase):
    def run_case(self, log=CLEAN, soul=SECRET):
        with tempfile.TemporaryDirectory() as tmp:
            data, bundle = Path(tmp) / "data", Path(tmp) / "bundle"
            (data / "logs").mkdir(parents=True)
            bundle.mkdir()
            (data / "config.yaml").write_text(FILES["config.yaml"])
            (data / "SOUL.md").write_text(soul)
            (data / "logs/agent.log").write_text(log)
            with tarfile.open(bundle / "bundle.tar.gz", "w:gz") as tar:
                for name, text in FILES.items():
                    info = tarfile.TarInfo("./" + name)
                    info.size = len(text.encode())
                    tar.addfile(info, io.BytesIO(text.encode()))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = meting.main(str(data), str(bundle))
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

    def test_green_and_old_lines_only_counted(self):
        rc, rows = self.run_case()
        self.assertEqual((rc, rows["measurement"]), (0, ("green", 0)))
        self.assertEqual(rows["conversation_turn_old"], ("count", 1))
        self.assertEqual(rows["warning_new"], ("count", 1))
        self.assertEqual(rows["toolsets_equal_bundle"], ("ok", 2))

    def test_new_message_text_is_red(self):
        rc, rows = self.run_case(CLEAN + f"  cache hit msg='{SECRET}'\n")
        self.assertEqual(rc, 1)
        self.assertEqual(rows["msg_with_text_new"], ("red", 1))
        self.assertEqual(rows["cache_hit_new"], ("red", 1))

    def test_no_new_lines_is_red(self):
        self.assertEqual(self.run_case("2026-12-20 10:00:00 INFO x\n")[0], 1)

    def test_changed_soul_is_red(self):
        rc, rows = self.run_case(soul="other")
        self.assertEqual((rc, rows["soul_equals_bundle"][0]), (1, "red"))


if __name__ == "__main__":
    unittest.main()
