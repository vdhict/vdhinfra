#!/usr/bin/env python3
"""storage/minio-swap-inventory/app/inventory.py against a fake mc with made-up data: counts only, never a name."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "kubernetes/main/apps/storage/minio-swap-inventory/app/inventory.py")
FAKE = '''#!%s
import json, os, sys, zipfile
args = sys.argv[1:]
if args[:2] == ["alias", "set"]:
    sys.stdin.read(); sys.exit(0)
if os.path.exists(os.path.join(os.environ["FAKE"], "fail")):
    print("made-up-secret-value", file=sys.stderr); sys.exit(1)
if args[0] == "ls":
    print("[x]     0B zz-alpha/"); print("[x]     0B zz-beta/"); print("[x]     0B zz-gamma/"); sys.exit(0)
kind = args[2]
with open(os.path.join(os.environ["FAKE"], kind + ".json")) as f, zipfile.ZipFile("x.zip", "w") as z:
    for n, v in json.load(f).items():
        z.writestr(n, v)
''' % sys.executable

BUCKET = {"zz-alpha/bucket-encryption.xml": "<S/>", "zz-beta/bucket-encryption.xml": "<S/>",
          "zz-beta/lifecycle.xml": "<L/>", "zz-beta/zz-odd-name": "x"}
SVC = {"zz-svc1": {"parent": "zz-root", "claims": None},
       "zz-svc2": {"parent": "zz-user", "claims": None, "sessionPolicy": {"Version": "1"}},
       "zz-svc3": {"parent": "zz-oidc-subject", "claims": {"zz-claim": "made-up-secret-value"}}}
IAM = {"iam-assets/users.json": json.dumps({"zz-user": {"secretKey": "made-up-secret-value"}}),
       "iam-assets/policies.json": json.dumps({"zz-pol": {}, "readonly": {}}),
       "iam-assets/groups.json": "{}",
       "iam-assets/svcaccts.json": json.dumps(SVC),
       "iam-assets/user_mappings.json": json.dumps({"zz-user": {}})}


class Inventory(unittest.TestCase):
    def run_it(self, fail=False):
        with tempfile.TemporaryDirectory() as d:
            mc = os.path.join(d, "mc")
            with open(mc, "w") as f:
                f.write(FAKE)
            os.chmod(mc, 0o755)
            for name, data in (("bucket", BUCKET), ("iam", IAM)):
                with open(os.path.join(d, name + ".json"), "w") as f:
                    json.dump(data, f)
            if fail:
                open(os.path.join(d, "fail"), "w").close()
            log = os.path.join(d, "termination")
            env = {"PATH": "/usr/bin:/bin", "MC": mc, "FAKE": d, "ENDPOINT": "http://s:9000", "TERMINATION_LOG": log,
                   "MINIO_ROOT_USER": "zz-root", "MINIO_ROOT_PASSWORD": "made-up-secret-value"}
            done = subprocess.run([sys.executable, "-B", SCRIPT], env=env, capture_output=True, text=True, timeout=30)
            with open(log) as f:
                return done, f.read()

    def test_counts_and_no_names(self):
        done, message = self.run_it()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for text in (done.stdout, done.stderr, message):
            self.assertNotIn("zz-", text)
            self.assertNotIn("made-up-secret-value", text)
        head, body = message.split(" ", 1)
        self.assertEqual(head, "INVENTORY=PASS")
        got = json.loads(body)
        self.assertEqual(got["buckets"], 3)
        self.assertEqual(got["bucket_settings"], {"bucket-encryption.xml": 2, "lifecycle.xml": 1, "other": 1})
        self.assertEqual(got["iam"], {"users": 1, "policies": 2, "groups": 0, "svcaccts": 3, "user_mappings": 1})
        self.assertEqual(got["svcaccts"], {"parent_root": 1, "parent_user": 1, "parent_other": 1,
                                           "with_claims": 1, "with_session_policy": 1})

    def test_mc_error_fails_closed_without_output_of_mc(self):
        done, message = self.run_it(fail=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue(message.startswith("INVENTORY=FAIL"), message)
        self.assertNotIn("made-up-secret-value", done.stdout + done.stderr + message)


if __name__ == "__main__":
    unittest.main()
