"""Incremental MinIO set provisioning. Subprocess payloads stay in pipes."""
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import runpy
import secrets
import string
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
GEN = runpy.run_path(str(ROOT / "hack/minio-iam/sets/gen.py"))
ALPHABET = string.ascii_letters + string.digits
VAULT = "mypka-cluster"


def random_key(length):
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def valid(value, length):
    return isinstance(value, str) and len(value) == length and all(c in ALPHABET for c in value)


def run(args, data=None):
    # No subprocess diagnostics or arguments in exceptions. Only op needs its token.
    env = os.environ.copy()
    if args[0] != "op":
        env.pop("OP_SERVICE_ACCOUNT_TOKEN", None)
    result = subprocess.run(args, cwd=ROOT, env=env, input=json.dumps(data).encode() if data else b"",
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise SystemExit(f"{args[0]} failed")
    return result.stdout


def merge(values, name):
    """Preserve all existing fields and refuse partial pairs or lost original keys."""
    ids = GEN["identities"]()
    merged = values.copy()
    for access in GEN["SETS"][name]:
        prefix = ids[access]["pfx"]
        ak, sk = prefix + "_ACCESS_KEY", prefix + "_SECRET_KEY"
        if ak not in values and sk not in values:
            if access not in GEN["ADDITIONS"][name]:
                raise SystemExit(f"missing original pair for {prefix}")
            merged[ak], merged[sk] = access, random_key(40)
        elif values.get(ak) != access or not valid(values.get(sk), 40):
            raise SystemExit(f"invalid pair for {prefix}")
    return merged


def extend(name):
    secret = "minio-iam-keys-" + name
    path = ROOT / "kubernetes/main/apps/storage/minio/app" / (secret + ".sops.yaml")
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"restore the original encrypted {secret} first")
    original = path.read_bytes()
    obj = json.loads(run(["sops", "--decrypt", "--output-type", "json", str(path)]))
    if (obj.get("kind") != "Secret" or obj["metadata"]["name"] != secret
            or obj["metadata"]["namespace"] != "storage" or not isinstance(obj.get("stringData"), dict)):
        raise SystemExit("unexpected storage Secret")
    values = merge(obj["stringData"], name)
    if values == obj["stringData"]:
        return
    obj["stringData"] = values
    encrypted = run(["sops", "--encrypt", "--filename-override", str(path.relative_to(ROOT)),
                     "--input-type", "json", "--output-type", "yaml", "/dev/stdin"], obj)
    if b"ENC[" not in encrypted or any(v.encode() in encrypted for v in values.values()):
        raise SystemExit("invalid encrypted output")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            tmp.write(encrypted)
            tmp.flush()
            if json.loads(run(["sops", "--decrypt", "--input-type", "yaml", "--output-type",
                               "json", str(pending)])) != obj or path.read_bytes() != original:
                raise SystemExit("verification failed or destination changed")
            os.fchmod(tmp.fileno(), 0o644)
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)
    print(path.relative_to(ROOT))


def op(action, *args, data=None):
    return run(["op", "item", action, "--vault", VAULT, "--format", "json", *args], data)


def tenant_items(entries, create):
    if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("title"), str) and e["title"].strip() for e in entries):
        raise SystemExit("invalid item listing")
    counts = Counter(e["title"] for e in entries)
    items = {app: app + "-backup" for app in GEN["MYPKA_APPS"]}
    for app, title in items.items():
        if counts[title] > 1 or (not counts[title] and (not create or app == "keukenbord")):
            raise SystemExit(f"missing or ambiguous item: {title}")
    return [(app, title, not counts[title]) for app, title in items.items()]


def tenant(create):
    staged = {}
    for app, title, missing in tenant_items(json.loads(op("list")), create):
        access = "volsync-" + app
        if missing:
            fields = [{"id": k, "label": k, "type": t, "value": v} for k, t, v in (
                ("ACCESS_KEY", "STRING", access), ("SECRET_KEY", "CONCEALED", random_key(40)),
                ("RESTIC_PASSWORD", "CONCEALED", random_key(48)))]
            op("create", "-", data={"title": title, "category": "API_CREDENTIAL", "fields": fields})
            print(title)
        record = json.loads(op("get", title, "--reveal"))
        fields = [f for f in record["fields"] if f.get("label") in ("ACCESS_KEY", "SECRET_KEY", "RESTIC_PASSWORD")]
        types = {f["label"]: f.get("type") for f in fields}
        values = {f["label"]: f.get("value") for f in fields}
        if (record.get("title") != title or record.get("category") != "API_CREDENTIAL"
                or types != {"ACCESS_KEY": "STRING", "SECRET_KEY": "CONCEALED", "RESTIC_PASSWORD": "CONCEALED"}
                or len(fields) != 3 or values.get("ACCESS_KEY") != access
                or not valid(values.get("SECRET_KEY"), 40) or not valid(values.get("RESTIC_PASSWORD"), 48)):
            raise SystemExit(f"invalid item: {title}")
        for key in ("ACCESS_KEY", "SECRET_KEY"):
            staged["VS_" + GEN["pfx"](app) + "_" + key] = values[key]
    if not create:
        run(["kubectl", "create", "-f", "-"], {
            "apiVersion": "v1", "kind": "Secret",
            "metadata": {"name": "minio-iam-keys-volsync-mypka", "namespace": "storage"},
            "stringData": staged,
        })


if __name__ == "__main__":
    try:
        with open(__file__) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            action, = sys.argv[1:]
            if action in ("volsync-home", "volsync-family"):
                extend(action)
            elif action in ("create", "stage"):
                tenant(action == "create")
            else:
                raise SystemExit("unknown action")
    except Exception:
        raise SystemExit("key provisioning failed") from None
