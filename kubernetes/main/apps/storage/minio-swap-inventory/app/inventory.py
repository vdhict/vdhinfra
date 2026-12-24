#!/usr/bin/env python3
"""Read-only inventory of production MinIO before the move to Silo (tsk-2026-12-20-121): counts only.

Prints and writes to the termination message one line: INVENTORY=PASS {json} or INVENTORY=FAIL <exception type>.
Never a bucket, user, policy or account name, never a key or secret value, never mc output. The IAM export holds secret
keys: it stays in a temporary directory under TMPDIR (memory) and is removed. parent_other counts service accounts
whose parent is neither root nor an internal user (OIDC, STS, LDAP): their own claims do not travel with an export.
"""
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter

MC = os.environ.get("MC", "mc")
SETTINGS = {"bucket-encryption.xml", "lifecycle.xml", "policy.json", "tagging.xml", "versioning.xml",
            "object-lock.xml", "quota.json", "notification.xml", "replication.xml", "bucket-targets.json", "cors.xml"}
IAM = ("users", "policies", "groups", "svcaccts", "user_mappings", "group_mappings", "stsuser_mappings",
       "stsgroup_mappings")


def mc(*args, cwd=None, stdin=None):
    done = subprocess.run([MC, *args], cwd=cwd, input=stdin, capture_output=True, timeout=60)
    if done.returncode:
        raise RuntimeError
    return done.stdout.decode(errors="replace")


def export(kind):
    """{entry name: bytes} of one `mc admin cluster <kind> export`."""
    with tempfile.TemporaryDirectory() as tmp:
        mc("admin", "cluster", kind, "export", "src", cwd=tmp)
        zips = [f for f in os.listdir(tmp) if f.endswith(".zip")]
        if len(zips) != 1:
            raise RuntimeError
        with zipfile.ZipFile(os.path.join(tmp, zips[0])) as z:
            return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def inventory():
    root = os.environ["MINIO_ROOT_USER"]
    mc("alias", "set", "src", os.environ["ENDPOINT"],
       stdin=f"{root}\n{os.environ['MINIO_ROOT_PASSWORD']}\n".encode())
    buckets = len([line for line in mc("ls", "src").splitlines() if line.strip()])
    settings = Counter(name if name in SETTINGS else "other"
                       for name in (entry.rsplit("/", 1)[-1] for entry in export("bucket")))
    files = {entry.rsplit("/", 1)[-1]: data for entry, data in export("iam").items()}
    iam = {kind: json.loads(files[kind + ".json"]) for kind in IAM if kind + ".json" in files}
    if not buckets or "users" not in iam or "svcaccts" not in iam:
        raise RuntimeError
    users, accounts = iam["users"], iam["svcaccts"].values()
    parents = Counter("parent_root" if a.get("parent") == root else
                      "parent_user" if a.get("parent") in users else "parent_other" for a in accounts)
    return {"buckets": buckets, "bucket_settings": dict(sorted(settings.items())),
            "iam": {kind: len(value) for kind, value in iam.items()},
            "svcaccts": {**{k: parents[k] for k in ("parent_root", "parent_user", "parent_other")},
                         "with_claims": sum(1 for a in accounts if a.get("claims")),
                         "with_session_policy": sum(1 for a in accounts if a.get("sessionPolicy"))}}


def main():
    os.umask(0o077)
    try:
        line, code = "INVENTORY=PASS " + json.dumps(inventory(), separators=(",", ":")), 0
    except Exception as error:  # the message of an exception may quote data: the type only
        line, code = f"INVENTORY=FAIL {type(error).__name__}", 1
    print(line)
    with open(os.environ.get("TERMINATION_LOG", "/dev/termination-log"), "w") as handle:
        handle.write(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
