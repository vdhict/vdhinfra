#!/usr/bin/env python3
"""migrate.py against a fake server in memory (no mc, no network)."""
import filecmp
import os
import socket
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "kubernetes", "main", "apps")
APP = os.path.join(ROOT, "storage", "silo-migrate", "app")
sys.dont_write_bytecode = True
sys.path.insert(0, APP)
import migrate  # noqa: E402

REAL_FENCED = migrate.fenced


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
        self.assertRaisesRegex(migrate.Fail, "fence it first", self.final, False)

    def final(self, *fence):
        """Run the final phase; fence is what each fence check answers in turn."""
        answers = iter(fence)
        with mock.patch.object(migrate, "fenced", lambda: next(answers)), \
                mock.patch.object(migrate, "mirror", lambda bucket, extra: True), \
                mock.patch.object(migrate.bucket_settings, "main", lambda argv: 0):
            migrate.run("final")
        self.assertEqual(list(answers), [], "a fence check was skipped")

    def test_final_passes_when_fenced_before_and_after(self):
        self.final(True, True)

    def test_final_fails_when_the_fence_opened_during_the_check(self):
        self.assertRaisesRegex(migrate.Fail, "opened", self.final, True, False)

    def test_fence_check_without_dns_is_no_proof(self):
        with mock.patch.object(migrate.socket, "getaddrinfo", side_effect=socket.gaierror):
            self.assertRaises(OSError, REAL_FENCED)

    def test_fence_check_reads_a_refused_connection_as_closed(self):
        with mock.patch.object(migrate.socket, "getaddrinfo", return_value=[]), \
                mock.patch.object(migrate.socket, "create_connection", side_effect=ConnectionRefusedError):
            self.assertTrue(REAL_FENCED())

    def copy(self, *results):
        """Run the copy phase with one bucket; results is what each mirror pass answers in turn."""
        answers = iter(results)
        with mock.patch.object(migrate, "mirror", lambda bucket, extra: next(answers)):
            migrate.run("copy")

    def test_copy_repeats_a_bucket_with_errors(self):
        self.copy(False, True)

    def test_copy_fails_when_one_bucket_keeps_failing(self):
        self.data["a"]["two"] = {}
        self.data["b"]["two"] = {}
        with mock.patch.object(migrate, "mirror", lambda bucket, extra: bucket != "two"):
            self.assertRaisesRegex(migrate.Fail, "1 of 2", migrate.run, "copy")

    def test_settings_refuses_filled_silo(self):
        self.assertRaises(migrate.Fail, migrate.run, "settings")

    def test_same_settings_tool_as_proven(self):
        proven = os.path.join(ROOT, "minio-canary", "bucket-settings", "app", "bucket_settings.py")
        self.assertTrue(filecmp.cmp(proven, os.path.join(APP, "bucket_settings.py"), shallow=False))


if __name__ == "__main__":
    unittest.main()
