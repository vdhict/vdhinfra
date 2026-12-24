#!/usr/bin/env python3
"""migrate.py against a fake server in memory (no mc, no network)."""
import filecmp
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "kubernetes", "main", "apps")
APP = os.path.join(ROOT, "storage", "silo-migrate", "app")
sys.dont_write_bytecode = True
sys.path.insert(0, APP)
import migrate  # noqa: E402


class Pool:
    map = staticmethod(map)


class Migrate(unittest.TestCase):
    def setUp(self):
        self.data = {"a": {"one": {"x": "1", "y": "2"}}, "b": {"one": {"x": "1", "y": "2"}}}
        self.stuck = set()
        migrate.buckets = lambda: (sorted(self.data["a"]), sorted(self.data["b"]))
        migrate.keys = lambda side, bucket: set(self.data[side][bucket])
        migrate.fingerprint = lambda p: (self.data[p[0]][p.split("/")[1]][p.split("/")[2]], "")
        migrate.mc = self.cp
        migrate.print = lambda *a, **k: None

    def cp(self, *args):
        src, dst = (p.split("/") for p in args[-2:])
        if src[2] not in self.stuck:
            self.data["b"][dst[1]][dst[2]] = self.data["a"][src[1]][src[2]]

    def test_equal(self):
        migrate.check(Pool)

    def test_stale_object_is_copied(self):
        self.data["b"]["one"]["x"] = "old"
        migrate.check(Pool)
        self.assertEqual(self.data["b"]["one"]["x"], "1")

    def test_still_different_fails(self):
        self.data["b"]["one"]["x"] = "old"
        self.stuck.add("x")
        self.assertRaises(migrate.Fail, migrate.check, Pool)

    def test_missing_key_fails(self):
        del self.data["b"]["one"]["y"]
        self.assertRaises(migrate.Fail, migrate.check, Pool)

    def test_final_refuses_unfenced(self):
        migrate.fenced = lambda: False
        self.assertRaises(migrate.Fail, migrate.run, "final")

    def test_settings_refuses_filled_silo(self):
        self.assertRaises(migrate.Fail, migrate.run, "settings")

    def test_same_settings_tool_as_proven(self):
        proven = os.path.join(ROOT, "minio-canary", "bucket-settings", "app", "bucket_settings.py")
        self.assertTrue(filecmp.cmp(proven, os.path.join(APP, "bucket_settings.py"), shallow=False))


if __name__ == "__main__":
    unittest.main()
