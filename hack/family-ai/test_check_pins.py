import hashlib
import json
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # runs from the repo root too
from check_pins import CLOUD, problems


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
        self.assertEqual(problems(self.profile()), [])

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
