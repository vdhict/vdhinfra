#!/usr/bin/env python3
"""bucket_settings.py against a fake mc with made-up settings. No server, no cluster."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "kubernetes/main/apps/minio-canary/bucket-settings/app/bucket_settings.py")
FAKE = '''#!%s
import json, os, sys, zipfile
_, _, kind, verb, alias, *rest = sys.argv[1:]
state = os.path.join(os.environ["FAKE"], alias + "." + kind + ".json")
if verb == "export":
    if not os.path.exists(state):
        print("made-up-secret-value", file=sys.stderr); sys.exit(1)
    with zipfile.ZipFile(alias + "-x.zip", "w") as z:
        for n, v in json.load(open(state)).items():
            z.writestr(n, v)
else:
    with zipfile.ZipFile(rest[0]) as z:
        json.dump({n: z.read(n).decode() for n in z.namelist()}, open(state, "w"))
''' % sys.executable

BUCKET = {"alpha/bucket-encryption.xml": "<S><A>AES256</A></S>", "alpha/lifecycle.xml": "<L><D>7</D></L>",
          "beta/policy.json": '{"Version": "1", "Statement": []}'}
IAM = {"iam-assets/users.json": '{"demo": {"secretKey": "made-up-secret-value"}}'}


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.mc = os.path.join(self.dir, "mc")
        with open(self.mc, "w") as f:
            f.write(FAKE)
        os.chmod(self.mc, 0o700)
        self.state("old", "bucket", BUCKET)
        self.state("old", "iam", IAM)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, alias, kind, data):
        with open(os.path.join(self.dir, f"{alias}.{kind}.json"), "w") as f:
            json.dump(data, f)

    def run_it(self, *args):
        r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                           env={**os.environ, "MC": self.mc, "FAKE": self.dir})
        self.assertNotIn("made-up-secret-value", r.stdout + r.stderr)
        return r.returncode, r.stdout

    def test_round_trip(self):
        out = os.path.join(self.dir, "out")
        self.assertEqual(self.run_it("export", "old", out)[0], 0)
        self.assertEqual(os.stat(os.path.join(out, "iam-info.zip")).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_it("import", "new", out)[0], 0)
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual((code, "SETTINGS=PASS" in text), (0, True), text)

    def test_missing_and_changed_are_named(self):
        self.state("new", "bucket", {"alpha/lifecycle.xml": "<L><D>8</D></L>", "beta/policy.json": BUCKET["beta/policy.json"]})
        self.state("new", "iam", IAM)
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("bucket missing: alpha/bucket-encryption.xml", text)
        self.assertIn("bucket differs: alpha/lifecycle.xml", text)

    def test_layout_and_order_do_not_count(self):
        self.state("new", "bucket", {**BUCKET, "alpha/lifecycle.xml": "<L>\n <D>7</D>\n</L>\n",
                                     "beta/policy.json": '{"Statement":[],"Version":"1"}'})
        self.state("new", "iam", IAM)
        self.assertEqual(self.run_it("compare", "old", "new")[0], 0)

    def test_unreachable_and_empty_fail_closed(self):
        self.assertEqual(self.run_it("compare", "old", "gone")[0], 2)
        self.state("old", "bucket", {})
        self.assertEqual(self.run_it("inventory", "old")[0], 2)
        self.assertEqual(self.run_it("compare", "old", "old")[0], 64)

    def test_server_write_times_do_not_count(self):
        for alias, stamp in (("old", "2026-01-01T00:00:00Z"), ("new", "2026-01-02T00:00:00Z")):
            self.state(alias, "bucket", {**BUCKET, "alpha/lifecycle.xml":
                       f"<L><D>7</D><ExpiryUpdatedAt>{stamp}</ExpiryUpdatedAt></L>"})
            self.state(alias, "iam", {**IAM, "iam-assets/user_mappings.json":
                       json.dumps({"demo": {"version": 1, "policy": "p", "updatedAt": stamp}})})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 0, text)

    def test_differences_name_the_fields_never_values_or_identities(self):
        self.state("new", "bucket", {**BUCKET, "alpha/lifecycle.xml": "<L><D>8</D></L>"})
        self.state("new", "iam", {"iam-assets/users.json": '{"demo": {"secretKey": "other-made-up"}}'})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("bucket differs: alpha/lifecycle.xml [D]\n", text)
        self.assertIn("iam differs: iam-assets/users.json [secretKey]\n", text)
        for hidden in ("demo", "other-made-up"):
            self.assertNotIn(hidden, text)

    def test_inventory_counts(self):
        code, text = self.run_it("inventory", "old")
        self.assertEqual(code, 0)
        self.assertIn("bucket lifecycle.xml: 1 in alpha", text)


if __name__ == "__main__":
    unittest.main()
