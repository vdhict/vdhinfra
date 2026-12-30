"""Offline checks for hack/minio-iam/keys-volsync-home.sh."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
IAM = Path("hack/minio-iam")
STORAGE = Path("kubernetes/main/apps/storage")
MINIO = STORAGE / "minio/app/kustomization.yaml"
JOBS = STORAGE / "minio-iam-rest/app/kustomization.yaml"
OUT = MINIO.with_name("minio-iam-keys-volsync-home.sops.yaml")
SCRIPT = IAM / "keys-volsync-home.sh"
GEN = IAM / "sets/gen.py"
SECRET = "FakeKey123" * 4
APPS = ["headscale", "evcc", "evcc-state", "mosquitto", "music-assistant",
        "scrypted", "calibre", "qbittorrent", "pgadmin",
        "home-assistant-homedir", "node-red-config", "influxdb-influxdb2"]
PREFIXES = {app: "VS_" + app.upper().replace("-", "_") for app in APPS}

FAKE = r'''#!/usr/bin/python3 -I
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
mode = os.environ["MODE"]
item = "minio-volsync-home"
prefixes = PREFIXES
secret = "FakeKey123" * 4
state = Path("item.json")
action = args[1] if Path(sys.argv[0]).name == "op" else "sops"
with open("calls", "a") as log:
    print(action, file=log)
assert secret not in str(args) and "fake-token" not in str(args)
if action == "sops":
    assert "OP_SERVICE_ACCOUNT_TOKEN" not in os.environ
    assert "fake-token" not in str(os.environ)
else:
    assert args[0] == "item" and args[args.index("--vault")+1] == "mypka-cluster"
    assert os.environ["OP_SERVICE_ACCOUNT_TOKEN"] == "fake-token"
if mode == action:
    print(secret, file=sys.stderr)
    print("partial" if action == "sops" else "[]")
    sys.exit(1)
if action == "list":
    if mode == "malformed":
        print('[{}]')
    elif mode == "ambiguous":
        print(json.dumps([{"title": item}] * 2))
    else:
        print(json.dumps([{"title": item}] if state.exists() else []))
elif action == "create":
    assert "-" in args and not state.exists()
    obj = json.load(sys.stdin)
    assert obj["title"] == item
    fields = {f["label"]: f for f in obj["fields"]}
    assert obj["category"] == "API_CREDENTIAL"
    assert len(fields) == len(obj["fields"]) == 2 * len(prefixes)
    keys = set()
    for app, prefix in prefixes.items():
        ak, sk = fields[prefix + "_ACCESS_KEY"], fields[prefix + "_SECRET_KEY"]
        assert ak["type"] == "STRING" and ak["value"] == "volsync-" + app
        assert sk["type"] == "CONCEALED"
        key = sk["value"]
        assert len(key) == 40 and key.isascii() and key.isalnum()
        keys.add(key)
    assert len(keys) == len(prefixes)
    state.write_text(json.dumps(obj))
    print(json.dumps(obj))
elif action == "get":
    assert item in args and "--reveal" in args
    obj = json.loads(state.read_text())
    if mode == "bad-key":
        obj["fields"][-1]["value"] = "!" * 40
    if mode == "bad-access":
        obj["fields"][0]["value"] = "wrong"
    if mode == "duplicate":
        obj["fields"].append(obj["fields"][0])
    print(json.dumps(obj))
elif action == "sops":
    assert Path(".sops.yaml").exists() and "--encrypt" in args
    out = Path(args[args.index("--filename-override")+1])
    assert str(out) == "kubernetes/main/apps/storage/minio/app/minio-iam-keys-volsync-home.sops.yaml"
    assert not out.exists()
    values = {f["label"]: f["value"] for f in json.loads(state.read_text())["fields"]}
    assert all(v not in str(args) and v not in str(os.environ) for v in values.values())
    assert json.load(sys.stdin) == {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": "minio-iam-keys-volsync-home", "namespace": "storage"},
        "stringData": values}
    print(values["VS_EVCC_SECRET_KEY"] if mode == "plaintext" else "ENC[fake]")
else:
    sys.exit(2)
'''


class VolsyncHomeKey(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        for path in (SCRIPT, GEN, MINIO, JOBS, Path(".sops.yaml")):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / path, self.root / path)
        # Patch only the temporary copy. Fail before execution if the lookup changes.
        script = self.root / SCRIPT
        source = script.read_text()
        lookup = "pwd.getpwuid(uid).pw_dir"
        self.assertEqual(source.count(lookup), 1)
        script.write_text(source.replace(lookup, repr(str(self.root))))
        self.token_file = self.root / ".config/op-sa/mypka-team.token"
        self.token_file.parent.mkdir(parents=True)
        for tool in ("op", "sops"):
            exe = self.root / tool
            exe.write_text(FAKE.replace("PREFIXES", repr(PREFIXES)))
            exe.chmod(0o755)
        self.state = self.root / "item.json"

    def invoke(self, calls, mode="", token="fake-token"):
        env = {"PATH": f"{self.root}:/bin:/usr/bin", "MODE": mode}
        if token is not None:
            env["OP_SERVICE_ACCOUNT_TOKEN"] = token
        result = subprocess.run([self.root / SCRIPT], cwd=self.root.parent, env=env,
                                text=True, capture_output=True)
        self.assertNotIn("fake-token", result.stdout + result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        if self.state.exists():
            fields = json.loads(self.state.read_text())["fields"]
            for field in fields:
                self.assertNotIn(field["value"], result.stdout + result.stderr)
        log = self.root / "calls"
        self.assertEqual(log.read_text().split() if log.exists() else [], calls.split())
        if mode == "invalid":
            self.assertIn("missing or invalid op service account token file", result.stderr.splitlines())
        if mode:
            self.assertNotEqual(result.returncode, 0)
            for path in (MINIO, JOBS):
                self.assertEqual((self.root / path).read_bytes(), (ROOT / path).read_bytes())
            if mode != "exists":
                self.assertFalse((self.root / OUT).exists())
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.root / OUT).read_text(), "ENC[fake]\n")
            self.assertIn("  - " + OUT.name, (self.root / MINIO).read_text().splitlines())
            prefix = "  - ../../../../../../hack/minio-iam/sets/"
            self.assertIn(prefix + "volsync-desktop\n" + prefix + "volsync-home\n",
                          (self.root / JOBS).read_text())

    def test_create(self):
        self.invoke("list create get sops")

    def test_reuse(self):
        self.invoke("list create get sops", "sops")
        original = self.state.read_bytes()
        self.invoke("list create get sops list get sops")
        self.assertEqual(self.state.read_bytes(), original)

    def test_malformed_listing(self):
        self.invoke("list", "malformed")

    def test_ambiguous_listing(self):
        self.invoke("list", "ambiguous")

    def test_invalid_secret(self):
        self.invoke("list create get", "bad-key")

    def test_wrong_access(self):
        self.invoke("list create get", "bad-access")

    def test_duplicate_field(self):
        self.invoke("list create get", "duplicate")

    def test_plaintext_output(self):
        self.invoke("list create get sops", "plaintext")

    def test_list_failure(self):
        self.invoke("list", "list")

    def test_create_failure(self):
        self.invoke("list create", "create")

    def test_get_failure(self):
        self.invoke("list create get", "get")

    def test_sops_failure(self):
        self.invoke("list create get sops", "sops")

    def test_missing_token(self):
        self.invoke("", "invalid", token=None)

    def test_empty_env_uses_file(self):
        self.token_file.write_text("  fake-token\n")
        self.token_file.chmod(0o600)
        self.invoke("list create get sops", token="")

    def test_unset_env_uses_file(self):
        self.token_file.write_text("fake-token")
        self.token_file.chmod(0o400)
        self.invoke("list create get sops", token=None)

    def test_env_wins(self):
        self.token_file.write_text("different-fake-token")
        self.token_file.chmod(0o600)
        self.invoke("list create get sops")

    def test_symlink_token(self):
        target = self.root / "target"
        target.write_text("fake-token")
        target.chmod(0o600)
        self.token_file.symlink_to(target)
        self.invoke("", "invalid", token="")

    def test_insecure_permissions(self):
        self.token_file.write_text("fake-token")
        for permissions in (0o640, 0o601):
            with self.subTest(permissions=permissions):
                self.token_file.chmod(permissions)
                self.invoke("", "invalid", token=None)

    def test_empty_file(self):
        for content in ("", " \t\n"):
            with self.subTest(content=content):
                self.token_file.write_text(content)
                self.token_file.chmod(0o600)
                self.invoke("", "invalid", token="")

    def test_existing_output(self):
        (self.root / OUT).write_text("original")
        self.invoke("", "exists")
        self.assertEqual((self.root / OUT).read_text(), "original")


class VolsyncHomeManifests(unittest.TestCase):
    def test_network_policy_selects_job(self):
        job = yaml.safe_load((ROOT / IAM / "sets/volsync-home/job.yaml").read_text())
        policy = yaml.safe_load((ROOT / JOBS.with_name("networkpolicy.yaml")).read_text())
        key = "app.kubernetes.io/name"
        label = job["spec"]["template"]["metadata"]["labels"][key]
        expressions = policy["spec"]["endpointSelector"]["matchExpressions"]
        self.assertTrue(any(expr["key"] == key and expr["operator"] == "In"
                            and label in expr["values"] for expr in expressions))

    def test_generator(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / GEN).parent.mkdir(parents=True)
        shutil.copy(ROOT / GEN, self.root / GEN)
        (self.root / IAM / "policies").mkdir()
        listing = subprocess.check_output([sys.executable, "-I", self.root / GEN], text=True)
        self.assertIn("volsync-home: minio-volsync-home", listing)
        paths = ["sets/volsync-home/job.yaml", "sets/volsync-home/kustomization.yaml"]
        paths.extend(f"policies/volsync-{app}-rw.json" for app in APPS)
        for path in paths:
            self.assertEqual((self.root / IAM / path).read_bytes(), (ROOT / IAM / path).read_bytes())

    def test_scoped_policies(self):
        bucket = "arn:aws:s3:::volsync"
        for app in APPS:
            with self.subTest(app=app):
                policy = ROOT / IAM / f"policies/volsync-{app}-rw.json"
                self.assertEqual(json.loads(policy.read_text())["Statement"], [
                    {"Effect": "Allow", "Action": ["s3:GetBucketLocation"], "Resource": [bucket]},
                    {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": [bucket],
                     "Condition": {"StringLike": {"s3:prefix": [f"{app}/*"]}}},
                    {"Effect": "Allow",
                     "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                                "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                     "Resource": [f"{bucket}/{app}/*"]},
                ])

    def test_job(self):
        folder = ROOT / IAM / "sets/volsync-home"
        resources = yaml.safe_load((folder / "kustomization.yaml").read_text())["resources"]
        self.assertEqual(resources, ["./job.yaml"])
        job = yaml.safe_load((folder / "job.yaml").read_text())["spec"]
        self.assertNotIn("ttlSecondsAfterFinished", job)
        pod = job["template"]["spec"]
        env = {}
        for container in pod["initContainers"] + pod["containers"]:
            self.assertNotIn("envFrom", container)
            entries = {e["name"]: e for e in container["env"]}
            env[container["name"]] = entries
            expected = {p + suffix: "minio-iam-keys-volsync-home"
                        for p in PREFIXES.values() for suffix in ("_ACCESS_KEY", "_SECRET_KEY")}
            if container["name"] == "iam-apply":
                expected.update(MINIO_ROOT_USER="minio-secret", MINIO_ROOT_PASSWORD="minio-secret")
            refs = {k: v["valueFrom"]["secretKeyRef"] for k, v in entries.items() if "valueFrom" in v}
            self.assertEqual(refs, {k: {"name": name, "key": k} for k, name in expected.items()})
        self.assertEqual(env["iam-apply"]["IDENTITIES"]["value"].split(),
                         [f"volsync-{a}-rw:volsync:{PREFIXES[a]}:volsync-{a}" for a in APPS])


if __name__ == "__main__":
    unittest.main()
