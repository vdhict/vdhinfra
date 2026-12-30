#!/usr/bin/env bash
# Stage the home VolSync backup keys for Flux. Only op receives the token.
# If OP_SERVICE_ACCOUNT_TOKEN is unset or empty, read .config/op-sa/mypka-team.token
# under the passwd home. Require a nonempty, user-owned regular file with
# no symlink or group/other permissions.
# A retry after failed encryption reuses the 1Password item.
set -euo pipefail
# Use builtins so no helper inherits the incoming token before exec.
dir=${0%/*}
[[ $dir != "$0" ]] || dir=.
# Extend the deployed SOPS set in place. The original 1Password item stays untouched.
if [[ $# == 1 && $1 == extend ]]; then
    exec /usr/bin/python3 -I "$dir/keysets.py" volsync-home
fi
[ "$#" -eq 0 ] || { echo "usage: $0 [extend]" >&2; exit 1; }
CDPATH= cd -- "$dir/../.."
exec /usr/bin/python3 -I - <<'PY'
import fcntl
import json
import os
from pathlib import Path
import pwd
import runpy
import secrets
import stat
import string
import subprocess
import tempfile

token_var = "OP_SERVICE_ACCOUNT_TOKEN"
token = os.environ.pop(token_var, "")
vault = "mypka-cluster"
item = "minio-volsync-home"
name = "minio-iam-keys-volsync-home"
storage = Path("kubernetes/main/apps/storage")
out = storage / "minio/app" / (name + ".sops.yaml")
sets = "../../../../../../hack/minio-iam/sets/"

# Serialize list/create in this checkout, including the refusal check.
lock = open("hack/minio-iam/keys-volsync-home.sh")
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
    minio: insert(minio, "minio-iam-keys-volsync-desktop.sops.yaml", out.name),
    jobs: insert(jobs, sets + "volsync-desktop", sets + "volsync-home"),
}


def file_token():
    error = "missing or invalid op service account token file"
    try:
        uid = os.getuid()
        home = Path(pwd.getpwuid(uid).pw_dir)
        path = home / ".config/op-sa/mypka-team.token"
        # Validate the opened file so a path swap cannot change what we read.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
                raise SystemExit(error)
            with open(fd, encoding="utf-8", closefd=False) as source:
                value = source.read().strip()
        finally:
            os.close(fd)
    except (OSError, KeyError, ValueError):
        raise SystemExit(error) from None
    if not value or "\0" in value:
        raise SystemExit(error)
    return value


op_env = {**os.environ, token_var: token or file_token()}


def run(args, data=None, *, env=None):
    # Even diagnostics can echo input. Only report the failed operation.
    stdin = {"stdin": subprocess.DEVNULL} if data is None else {"input": json.dumps(data).encode()}
    result = subprocess.run(args, env=env, **stdin,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise SystemExit(f"{' '.join(args[:3])} failed")
    return result.stdout


def op(action, *args, data=None):
    return run(["op", "item", action, "--vault", vault, "--format", "json", *args],
               data, env=op_env)


def read_op(action, *args):
    try:
        return json.loads(op(action, *args))
    except ValueError:
        raise SystemExit(f"invalid op item {action} response") from None


gen = runpy.run_path("hack/minio-iam/sets/gen.py")
apps = {"VS_" + gen["pfx"](app): "volsync-" + app for app in gen["HOME_APPS"]}
alphabet = string.ascii_letters + string.digits

# Only a successful, well-formed listing can establish absence.
items = read_op("list")
if not isinstance(items, list) or not all(
        isinstance(i, dict) and isinstance(i.get("title"), str) and i["title"].strip()
        for i in items):
    raise SystemExit("unexpected op item list response")
matches = sum(i["title"] == item for i in items)
if matches > 1:
    raise SystemExit(f"ambiguous item: {item}")
if not matches:
    fields = []
    for prefix, access in apps.items():
        key = "".join(secrets.choice(alphabet) for _ in range(40))
        for suffix, kind, value in (("_ACCESS_KEY", "STRING", access), ("_SECRET_KEY", "CONCEALED", key)):
            label = prefix + suffix
            fields.append({"id": label, "label": label, "type": kind, "value": value})
    op("create", "-", data={"title": item, "category": "API_CREDENTIAL", "fields": fields})

record = read_op("get", item, "--reveal")
error = "unexpected home VolSync credentials"
if (not isinstance(record, dict) or record.get("title") != item
        or record.get("category") != "API_CREDENTIAL" or not isinstance(record.get("fields"), list)):
    raise SystemExit(error)
# Ignore built-in fields such as notes. Never export unvalidated fields.
by_label = {}
for field in record["fields"]:
    if not isinstance(field, dict):
        raise SystemExit(error)
    label = field.get("label")
    if isinstance(label, str) and label.startswith("VS_"):
        if label in by_label:
            raise SystemExit(error)
        by_label[label] = field

values = {}
for prefix, access in apps.items():
    ak, sk = prefix + "_ACCESS_KEY", prefix + "_SECRET_KEY"
    public, private = by_label.get(ak, {}), by_label.get(sk, {})
    secret = private.get("value")
    if (public.get("type") != "STRING" or public.get("value") != access
            or private.get("type") != "CONCEALED" or not isinstance(secret, str)
            or len(secret) != 40 or any(c not in alphabet for c in secret)):
        raise SystemExit(error)
    values[ak], values[sk] = access, secret

# JSON is valid YAML. The override selects the apps age rule in .sops.yaml.
encrypted = run(["sops", "--encrypt", "--filename-override", str(out),
                 "--input-type", "json", "--output-type", "yaml", "/dev/stdin"], {
    "apiVersion": "v1", "kind": "Secret",
    "metadata": {"name": name, "namespace": "storage"},
    "stringData": values,
})
if not encrypted.strip() or any(value.encode() in encrypted for value in values.values()):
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
