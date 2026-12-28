#!/usr/bin/env bash
# Stage the desktop VM backup keys for Flux. Run once with OP_SERVICE_ACCOUNT_TOKEN.
# A retry after failed encryption reuses the 1Password item.
set -euo pipefail
[ "$#" -eq 0 ] || { echo "usage: $0" >&2; exit 1; }
: "${OP_SERVICE_ACCOUNT_TOKEN:?OP_SERVICE_ACCOUNT_TOKEN required}"
cd "$(dirname "$0")/../.."
exec /usr/bin/python3 -I - <<'PY'
import fcntl
import json
import os
from pathlib import Path
import secrets
import string
import subprocess
import tempfile

vault = "mypka-cluster"
access = "volsync-desktop-vm"
item = "minio-" + access
name = "minio-iam-keys-volsync-desktop"
storage = Path("kubernetes/main/apps/storage")
out = storage / "minio/app" / (name + ".sops.yaml")
sets = "../../../../../../hack/minio-iam/sets/"

# Serialize list/create in this checkout, including the refusal check.
lock = open("hack/minio-iam/keys-desktop-vm.sh")
fcntl.flock(lock, fcntl.LOCK_EX)
if out.exists() or out.is_symlink():
    raise SystemExit(f"{out} exists; not overwritten")


def insert(path, anchor, resource):
    lines = path.read_text().splitlines()
    entry = "  - " + resource
    if entry not in lines:
        lines.insert(lines.index("  - " + anchor) + 1, entry)
    return "\n".join(lines) + "\n"


minio = out.with_name("kustomization.yaml")
jobs = storage / "minio-iam-rest/app/kustomization.yaml"
updates = {
    minio: insert(minio, "minio-iam-keys-volsync-family.sops.yaml", out.name),
    jobs: insert(jobs, sets + "mirror", sets + "volsync-desktop"),
}


def run(args, data=None):
    # Even diagnostics can echo input. Only report the failed operation.
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": json.dumps(data).encode()}
    result = subprocess.run(args, **stdin,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise SystemExit(f"{' '.join(args[:3])} failed")
    return result.stdout


def op(action, *args, data=None):
    return run(["op", "item", action, "--vault", vault, "--format", "json", *args], data)


# Only a successful, well-formed listing can establish absence.
items = json.loads(op("list"))
if not isinstance(items, list) or not all(isinstance(i["title"], str) for i in items):
    raise SystemExit("unexpected op item list response")
matches = sum(i["title"] == item for i in items)
if matches > 1:
    raise SystemExit(f"ambiguous item: {item}")
if not matches:
    key = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
    op("create", "-", data={"title": item, "category": "API_CREDENTIAL", "fields": [
        {"id": "ACCESS_KEY", "label": "ACCESS_KEY", "type": "STRING", "value": access},
        {"id": "SECRET_KEY", "label": "SECRET_KEY", "type": "CONCEALED", "value": key},
    ]})

fields = json.loads(op("get", item, "--reveal"))["fields"]
values = {f.get("label"): f.get("value") for f in fields}
secret = values.get("SECRET_KEY")
if values.get("ACCESS_KEY") != access or not isinstance(secret, str) or len(secret) != 40:
    raise SystemExit("unexpected desktop VM credentials")

# JSON is valid YAML. The override selects the apps age rule in .sops.yaml.
del os.environ["OP_SERVICE_ACCOUNT_TOKEN"]
encrypted = run(["sops", "--encrypt", "--filename-override", str(out),
                 "--input-type", "json", "--output-type", "yaml", "/dev/stdin"], {
    "apiVersion": "v1", "kind": "Secret",
    "metadata": {"name": name, "namespace": "storage"},
    "stringData": {"VS_DESKTOP_VM_ACCESS_KEY": access, "VS_DESKTOP_VM_SECRET_KEY": secret},
})
if not encrypted.strip() or secret.encode() in encrypted or access.encode() in encrypted:
    raise SystemExit("invalid sops output")

# link publishes a complete file and cannot replace an existing destination.
with tempfile.NamedTemporaryFile(dir=out.parent) as tmp:
    tmp.write(encrypted)
    tmp.flush()
    os.fchmod(tmp.fileno(), 0o644)
    os.link(tmp.name, out)
for path, text in updates.items():
    path.write_text(text)
print(f"written: {out} and both kustomizations")
PY
