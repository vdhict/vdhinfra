import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # runs from the repo root too
from check_probe_pin import ROUTER, matches

CRONJOB = Path(__file__).resolve().parents[2] / "kubernetes/main/apps/family-ai/cloud-cutover/app/probe-cronjob.yaml"


class CheckProbePin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / ROUTER).parent.mkdir(parents=True)
        (self.d / ROUTER).write_bytes(b"router\n")
        self.yaml = self.d / "c.yaml"

    def pin(self, data):
        self.yaml.write_text('- {name: PIN_INIT_SHA256, value: "%s"}\n' % hashlib.sha256(data).hexdigest())

    def test_equal(self):
        self.pin(b"router\n")
        self.assertTrue(matches(self.d, self.yaml))

    def test_differs(self):
        self.pin(b"other\n")
        self.assertFalse(matches(self.d, self.yaml))

    def test_no_router_or_no_pin(self):
        self.yaml.write_text("env: []\n")
        self.assertFalse(matches(self.d, self.yaml))
        self.pin(b"router\n")
        (self.d / ROUTER).unlink()
        self.assertFalse(matches(self.d, self.yaml))

    def test_real_cronjob_has_one_pin(self):
        self.assertEqual(CRONJOB.read_text().count("name: PIN_INIT_SHA256"), 1)


if __name__ == "__main__":
    unittest.main()
