#!/usr/bin/env python3
"""Bucket settings and IAM from one server to another (tsk-2026-12-20-121), through `mc admin cluster`.

  bucket_settings.py inventory SRC       count which settings exist per kind (read only)
  bucket_settings.py export SRC DIR      write bucket-metadata.zip and iam-info.zip, mode 600
  bucket_settings.py import DST DIR      load both zips into DST
  bucket_settings.py compare SRC DST     export both again and compare entry by entry

SRC and DST are mc aliases, made beforehand. iam-info.zip holds secret keys: this script prints only counts, file
names and bucket names, never a value and never mc output. It fails closed: any mc error or empty export is exit 2.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from xml.etree import ElementTree

KINDS = {"bucket": "bucket-metadata.zip", "iam": "iam-info.zip"}
MC = os.environ.get("MC", "mc")


class Fail(Exception):
    pass


def mc(args, cwd=None):
    r = subprocess.run([MC, *args], cwd=cwd, capture_output=True)
    if r.returncode:
        raise Fail(f"mc {' '.join(args[:4])} rc={r.returncode}")


def export(alias, out):
    os.makedirs(out, mode=0o700, exist_ok=True)
    for kind, name in KINDS.items():
        with tempfile.TemporaryDirectory() as tmp:
            mc(["admin", "cluster", kind, "export", alias], cwd=tmp)
            found = [f for f in os.listdir(tmp) if f.endswith(".zip")]
            if len(found) != 1:
                raise Fail(f"{kind} export: {len(found)} zip files")
            dest = os.path.join(out, name)
            shutil.move(os.path.join(tmp, found[0]), dest)
            os.chmod(dest, 0o600)


# Bookkeeping the server stamps at write time (an import is a write), not a setting.
WRITE_TIMES = ("updatedAt", "ExpiryUpdatedAt")


# Lists that IAM and S3 policies define as sets: the server writes them in any order.
SET_KEYS = ("Statement", "Action", "NotAction", "Resource", "NotResource", "AWS")


def canonical(value, strip_at, depth=0):
    """Write times go only as the item's own field (depth strip_at), never where the name could be an identity."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if depth == strip_at and k in WRITE_TIMES:
                continue
            v = canonical(v, strip_at, depth + 1)
            if k in SET_KEYS and isinstance(v, list):
                v = sorted(v, key=lambda x: json.dumps(x, sort_keys=True))
            out[k] = v
        return out
    if isinstance(value, list):
        return [canonical(v, strip_at, depth + 1) for v in value]
    return value


def normal(data, kind):
    """Layout, set order and write times do not count; every other value does."""
    try:
        return json.dumps(canonical(json.loads(data), 1 if kind == "iam" else 0), sort_keys=True).encode()
    except ValueError:
        data = re.sub(rb"<ExpiryUpdatedAt>[^<]*</ExpiryUpdatedAt>", b"", data)
        return re.sub(rb">\s+<", b"><", data.strip())


def describe(key, a, b):
    """One key that differs: what happened to it, with key names only (the version number is the one value shown)."""
    if key not in a or key not in b:
        side, value = ("added", b.get(key)) if key in b else ("removed", a.get(key))
        return f"{key} {side}({','.join(sorted(value))})" if isinstance(value, dict) and value else f"{key} {side}"
    x, y = a[key], b[key]
    if key == "version" and type(x) is int and type(y) is int:
        return f"{key} {x}>{y}"
    if isinstance(x, list) and isinstance(y, list):
        p, q = (Counter((k, json.dumps(v, sort_keys=True)) for e in side if isinstance(e, dict) for k, v in e.items())
                for side in (x, y))
        inner = sorted({k for k, _ in (p - q) + (q - p)})
        if inner:
            return f"{key} changed({','.join(inner)})"
    if type(x) is not type(y):
        inner = f"({','.join(sorted(y))})" if isinstance(y, dict) else ""
        return f"{key} changed {type(x).__name__}>{type(y).__name__}{inner}"
    return f"{key} changed"


# Built in by Silo 2026-12-16 and unknown to MinIO 2024-09: names, actions and resource as in silo-pkg v3.17.5,
# policy/constants.go. One on one side only is left out of the comparison only when no mapping attaches it and its
# document is still this one; any other policy on one side only is loss.
_TABLES = "arn:aws:s3tables:::*"
_TABLES_READ = ("s3tables:", "GetWarehouse GetWarehouseEncryption GetWarehouseMaintenanceConfiguration "
                "GetWarehousePolicy ListWarehouses GetNamespace ListNamespaces GetTable ListTables GetTableData "
                "GetTableEncryption GetTableMaintenanceConfiguration GetTableMaintenanceJobStatus "
                "GetTableMetadataLocation GetTablePolicy GetView ListViews GetConfig TableMetrics")
_TABLES_WRITE = ("s3tables:", "UpdateNamespaceProperties PutTableData CreateTable UpdateTable "
                 "UpdateTableMetadataLocation RenameTable RegisterTable CreateView UpdateView RenameView DeleteView "
                 "RegisterView")


def _document(resource, *groups):
    statement = {"Effect": "Allow", "Action": sorted(p + a for p, names in groups for a in names.split())}
    if resource:
        statement["Resource"] = [resource]
    return {"Version": "2012-10-17", "Statement": [statement]}


SILO_BUILT_IN = {
    "consolereadonly": _document("arn:aws:s3:::*", ("s3:", "GetBucketLocation GetObject ListBucket")),
    "iamAdmin": _document(None, ("admin:", "CreateUser DeleteUser ListUsers EnableUser DisableUser GetUser "
        "AddUserToGroup RemoveUserFromGroup GetGroup ListGroups EnableGroup DisableGroup CreatePolicy DeletePolicy "
        "GetPolicy AttachUserOrGroupPolicy UpdatePolicyAssociation ListUserPolicies CreateServiceAccount "
        "UpdateServiceAccount RemoveServiceAccount ListServiceAccounts ListTemporaryAccounts ExportIAM ImportIAM")),
    "infraAdmin": _document(None, ("admin:", "ServerUpdate ServiceRestart ServiceStop ServiceFreeze ServiceCordon "
        "ServerInfo StorageInfo ConfigUpdate Heal ForceUnlock Decommission Rebalance SetBucketQuota GetBucketQuota "
        "SetTier ListTier LicenseInfo DataUsageInfo ImportBucketMetadata ExportBucketMetadata StartBatchJob "
        "ListBatchJobs DescribeBatchJob CancelBatchJob GenerateBatchJob InventoryControl ClusterInfo PoolList "
        "PoolInfo NodeList NodeInfo SetInfo DriveList DriveInfo")),
    "tablesAdmin": _document(_TABLES, ("s3tables:", "*")),
    "tablesReadOnly": _document(_TABLES, _TABLES_READ),
    "tablesReadWrite": _document(_TABLES, _TABLES_READ, _TABLES_WRITE),
}


def attached(*sides):
    """Every policy name that a user, group or STS mapping on either side points at."""
    found = set()
    for side in sides:
        for entry, data in side.items():
            if entry.endswith("_mappings.json"):
                for item in json.loads(data).values():
                    found.update(n.strip() for n in item.get("policy", "").split(","))
    return found


def as_built_in(document):
    """Without the empty fields a server may write (Sid, Resource, Condition)."""
    if not isinstance(document, dict) or not isinstance(document.get("Statement"), list):
        return document
    return dict(document, Statement=[{k: v for k, v in s.items() if v not in ("", [], {}, None)}
                                     if isinstance(s, dict) else s for s in document["Statement"]])


def settle(entry, a, b, in_use):
    """Known server habits that are not loss, in either direction (there: MinIO to Silo, back: Silo to MinIO):
    mapping format 0 (MinIO) against 1 (Silo), the unchanged, unattached policies only Silo has built in, and the claims Silo builds for internal users where MinIO
    exports none. Returns the pair and the number of built-in policies left out."""
    name = entry.rsplit("/", 1)[-1]
    if not (name.endswith("_mappings.json") or name in ("policies.json", "svcaccts.json")):
        return a, b, 0
    x, y = json.loads(a), json.loads(b)
    extra = 0
    if name == "svcaccts.json":
        for who in x.keys() & y.keys():
            for old, new in ((x[who], y[who]), (y[who], x[who])):
                kind = "embedded-policy" if old.get("sessionPolicy") else "inherited-policy"
                built = {"accessKey": who, "parent": old.get("parent"), "sa-policy": kind}
                if "claims" in old and old["claims"] is None and new.get("claims") == built:
                    new["claims"] = None
    elif name == "policies.json":
        only = {n for n in (x.keys() ^ y.keys()) & SILO_BUILT_IN.keys() - in_use
                if as_built_in({**x, **y}[n]) == SILO_BUILT_IN[n]}
        extra = len(only)
        x, y = ({k: v for k, v in side.items() if k not in only} for side in (x, y))
    else:
        for who in x.keys() & y.keys():
            versions = [x[who].get("version"), y[who].get("version")]
            if all(type(v) is int for v in versions) and sorted(versions) == [0, 1]:
                x[who]["version"] = y[who]["version"] = 1
    return json.dumps(x, sort_keys=True).encode(), json.dumps(y, sort_keys=True).encode(), extra


def json_fields(a, b, depth=0, skip=0):
    """Which keys differ between a and b. The first skip levels are identities, never named."""
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return set()
    found = set()
    for key in a.keys() | b.keys():
        if key in a and key in b and a[key] == b[key]:
            continue
        deeper = json_fields(a.get(key), b.get(key), depth + 1, skip)
        if not deeper and depth >= skip:
            deeper = {describe(key, a, b)}
        elif not deeper and (key not in a or key not in b):
            deeper = {"item added" if key in b else "item removed"}
        found |= deeper
    return found


def fields(kind, a, b):
    """Which settings differ, as key or tag names only, never a value."""
    try:
        return sorted(json_fields(json.loads(a), json.loads(b), skip=1 if kind == "iam" else 0))
    except ValueError:
        pass
    try:
        x, y = (Counter((e.tag.rsplit("}", 1)[-1], (e.text or "").strip(), tuple(sorted(e.attrib.items())))
                        for e in ElementTree.fromstring(d).iter()) for d in (a, b))
    except ElementTree.ParseError:
        return []
    return sorted({item[0] for item in (x - y) + (y - x)})


def entries(path, kind):
    with zipfile.ZipFile(path) as z:
        found = {n: normal(z.read(n), kind) for n in z.namelist() if not n.endswith("/")}
    if not found:
        raise Fail(f"{os.path.basename(path)}: empty")
    return found


def inventory(alias):
    with tempfile.TemporaryDirectory() as tmp:
        export(alias, tmp)
        for kind, name in KINDS.items():
            found = entries(os.path.join(tmp, name), kind)
            per = {}
            for entry in found:
                per.setdefault(entry.rsplit("/", 1)[-1], []).append(entry.split("/")[0])
            for setting, where in sorted(per.items()):
                where = f" in {','.join(sorted(where))}" if kind == "bucket" else ""
                print(f"{kind} {setting}: {len(per[setting])}{where}")


def compare(src, dst, names=None):
    """1 on any difference; names, if given, collects one line per differing entry."""
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        export(src, os.path.join(tmp, "a"))
        export(dst, os.path.join(tmp, "b"))
        for kind, name in KINDS.items():
            a, b = (entries(os.path.join(tmp, side, name), kind) for side in "ab")
            in_use = attached(a, b) if kind == "iam" else set()
            for n in a.keys() & b.keys():
                if kind == "iam":
                    a[n], b[n], extra = settle(n, a[n], b[n], in_use)
                    if extra:
                        print(f"iam note: {extra} Silo built-in policies on one side only")
            diff = [("missing", n) for n in a.keys() - b.keys()]
            diff += [("extra", n) for n in b.keys() - a.keys()]
            diff += [("differs", n) for n in a.keys() & b.keys() if a[n] != b[n]]
            for what, entry in sorted(diff, key=lambda d: d[1]):
                line = f"{kind} {what}: {entry}"
                if what == "differs" and fields(kind, a[entry], b[entry]):
                    line += f" [{','.join(fields(kind, a[entry], b[entry]))}]"
                print(line)
                if names is not None:
                    names.append(line)
            print(f"{kind}: {len(a)} source entries, {len(diff)} differences")
            bad += len(diff)
    print("SETTINGS=FAIL" if bad else "SETTINGS=PASS")
    return 1 if bad else 0


def main(argv):
    os.umask(0o077)
    try:
        if len(argv) == 2 and argv[0] == "inventory":
            inventory(argv[1])
        elif len(argv) == 3 and argv[0] == "export":
            export(argv[1], argv[2])
            print("exported")
        elif len(argv) == 3 and argv[0] == "import":
            for kind, name in KINDS.items():
                path = os.path.abspath(os.path.join(argv[2], name))
                entries(path, kind)
                mc(["admin", "cluster", kind, "import", argv[1], path])
            print("imported; run compare, the import exit code proves nothing")
        elif len(argv) == 3 and argv[0] == "compare" and argv[1] != argv[2]:
            return compare(argv[1], argv[2])
        else:
            print(__doc__)
            return 64
    except (Fail, OSError, zipfile.BadZipFile) as e:
        print(f"SETTINGS=FAIL {e if isinstance(e, Fail) else type(e).__name__}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
