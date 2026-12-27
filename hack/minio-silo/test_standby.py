#!/usr/bin/env python3
"""The standby copy of Silo (storage/silo-standby): pass.sh and watch.sh against a fake mc, the marker page. No server."""
import importlib.util
import os
import subprocess
import tempfile
import unittest

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "kubernetes/main/apps/storage/silo-standby/app")
FAKE = '''#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$1 $2" in
  "alias set") cat > /dev/null ;;
  "ls src") [ -e "$FAKE/ls-fails" ] && exit 1; cat "$FAKE/buckets" ;;
  "mirror --quiet") [ -e "$FAKE/error-line" ] && echo "mc: <ERROR> made up" >&2
                    [[ "$*" == *"$(cat "$FAKE/fails" 2>/dev/null || echo ^none^)"* ]] && exit 1; exit 0 ;;
esac
'''


class Scripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        with open(os.path.join(self.d, "mc"), "w") as f:
            f.write(FAKE)
        os.chmod(os.path.join(self.d, "mc"), 0o755)
        self.write("buckets", "[2026-01-01 00:00:00 UTC]     0B alpha/\n[2026-01-01 00:00:00 UTC]     0B beta/\n")
        self.env = {"PATH": self.d + ":/usr/bin:/bin", "FAKE": self.d, "STATE": self.d, "SOURCE": "http://src:9000",
                    "DESTINATION": "http://dst:9000", "MINIO_ROOT_USER": "u", "MINIO_ROOT_PASSWORD": "made-up-pw",
                    "ONCE": "1", "BUCKETS": "alpha beta"}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.d, name), "w") as f:
            f.write(text)

    def run_script(self, name):
        done = subprocess.run(["bash", os.path.join(APP, name)], env=self.env, capture_output=True, text=True, timeout=30)
        calls = os.path.join(self.d, "calls")
        return done, open(calls).read() if os.path.exists(calls) else ""

    def last_clean(self):
        path = os.path.join(self.d, "last-clean")
        return int(open(path).read()) if os.path.exists(path) else 0

    def test_clean_pass_records_time_and_never_removes(self):
        done, calls = self.run_script("pass.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("src/alpha dst/alpha", calls)
        self.assertIn("src/beta dst/beta", calls)
        self.assertNotIn("--remove", calls)
        self.assertNotIn("made-up-pw", calls + done.stdout + done.stderr)
        self.assertGreater(self.last_clean(), 1_700_000_000)

    def test_failed_bucket_is_not_clean_but_others_are_copied(self):
        self.write("fails", "src/alpha")
        done, calls = self.run_script("pass.sh")
        self.assertIn("src/beta dst/beta", calls)
        self.assertEqual(self.last_clean(), 0)

    def test_error_line_with_exit_0_is_not_clean(self):
        self.write("error-line", "")
        self.run_script("pass.sh")
        self.assertEqual(self.last_clean(), 0)

    def test_list_error_and_empty_list_are_not_clean(self):
        self.write("ls-fails", "")
        self.run_script("pass.sh")
        self.assertEqual(self.last_clean(), 0)
        os.remove(os.path.join(self.d, "ls-fails"))
        self.write("buckets", "")
        self.run_script("pass.sh")
        self.assertEqual(self.last_clean(), 0)

    def test_watch_covers_every_bucket_and_ends_when_one_stops(self):
        done, calls = self.run_script("watch.sh")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("--watch --preserve --overwrite src/alpha dst/alpha", calls)
        self.assertIn("src/beta dst/beta", calls)
        self.assertNotIn("--remove", calls)


class Page(unittest.TestCase):
    def test_page_has_full_pass_time_and_zero_when_never(self):
        spec = importlib.util.spec_from_file_location("marker", os.path.join(APP, "marker.py"))
        marker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(marker)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "last-clean")
            self.assertIn("\nsilo_mirror_full_pass_timestamp_seconds 0\n", marker.page({"a": 5}, path))
            with open(path, "w") as f:
                f.write("1700000000\n")
            text = marker.page({"a": 5}, path)
            self.assertIn("\nsilo_mirror_full_pass_timestamp_seconds 1700000000\n", text)
            self.assertIn('silo_mirror_marker_timestamp_seconds{bucket="a"} 5\n', text)


if __name__ == "__main__":
    unittest.main()
