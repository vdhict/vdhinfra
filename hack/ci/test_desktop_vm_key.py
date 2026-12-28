"""Offline checks for hack/minio-iam/keys-desktop-vm.sh."""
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
OUT = MINIO.with_name("minio-iam-keys-volsync-desktop.sops.yaml")
SCRIPT = IAM / "keys-desktop-vm.sh"
GEN = IAM / "sets/gen.py"
SECRET = "FakeKey123" * 4

FAKE = r'''#!/usr/bin/python3 -I
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
mode = os.environ["MODE"]
item = "minio-volsync-desktop-vm"
access = "volsync-desktop-vm"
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
    print(json.dumps([{"title": item}] if state.exists() else []))
elif action == "create":
    assert "-" in args and not state.exists()
    obj = json.load(sys.stdin)
    assert obj["title"] == item
    fields = {f["label"]: f for f in obj["fields"]}
    assert fields["SECRET_KEY"]["type"] == "CONCEALED"
    assert len(fields["SECRET_KEY"]["value"]) == 40
    state.write_text(json.dumps(obj))
    print(json.dumps(obj))
elif action == "get":
    assert item in args and "--reveal" in args
    print(state.read_text())
elif action == "sops":
    assert Path(".sops.yaml").exists() and "--encrypt" in args
    out = Path(args[args.index("--filename-override")+1])
    assert str(out) == "kubernetes/main/apps/storage/minio/app/minio-iam-keys-volsync-desktop.sops.yaml"
    assert not out.exists()
    values = {f["label"]: f["value"] for f in json.loads(state.read_text())["fields"]}
    assert values["ACCESS_KEY"] == access
    assert values["SECRET_KEY"] not in str(args)
    assert json.load(sys.stdin) == {
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": "minio-iam-keys-volsync-desktop", "namespace": "storage"},
        "stringData": {"VS_DESKTOP_VM_ACCESS_KEY": access,
                       "VS_DESKTOP_VM_SECRET_KEY": values["SECRET_KEY"]}}
    print("ENC[fake]")
else:
    sys.exit(2)
'''


class DesktopKey(unittest.TestCase):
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
            exe.write_text(FAKE)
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
            key = next(f["value"] for f in fields if f["label"] == "SECRET_KEY")
            self.assertNotIn(key, result.stdout + result.stderr)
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
            self.assertIn(prefix + "mac-mini\n" + prefix + "volsync-desktop\n",
                          (self.root / JOBS).read_text())

    def test_create(self):
        self.invoke("list create get sops")

    def test_reuse(self):
        self.state.write_text(json.dumps({"fields": [
            {"label": "ACCESS_KEY", "value": "volsync-desktop-vm"},
            {"label": "SECRET_KEY", "value": SECRET}]}))
        self.invoke("list get sops")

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

    def test_network_policy_selects_job(self):
        job = yaml.safe_load((ROOT / IAM / "sets/volsync-desktop/job.yaml").read_text())
        policy = yaml.safe_load((ROOT / JOBS.with_name("networkpolicy.yaml")).read_text())
        key = "app.kubernetes.io/name"
        label = job["spec"]["template"]["metadata"]["labels"][key]
        expressions = policy["spec"]["endpointSelector"]["matchExpressions"]
        self.assertTrue(any(expr["key"] == key and expr["operator"] == "In"
                            and label in expr["values"] for expr in expressions))

    def test_generator(self):
        (self.root / IAM / "policies").mkdir()
        listing = subprocess.check_output([sys.executable, "-I", self.root / GEN], text=True)
        self.assertIn("volsync-desktop: minio-volsync-desktop-vm", listing)
        for path in ("policies/volsync-desktop-vm-rw.json", "sets/volsync-desktop/job.yaml",
                     "sets/volsync-desktop/kustomization.yaml"):
            self.assertEqual((self.root / IAM / path).read_bytes(), (ROOT / IAM / path).read_bytes())


if __name__ == "__main__":
    unittest.main()
