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


def normal(data):
    """Order and layout do not count; every value does."""
    try:
        return json.dumps(json.loads(data), sort_keys=True).encode()
    except ValueError:
        return re.sub(rb">\s+<", b"><", data.strip())


def entries(path):
    with zipfile.ZipFile(path) as z:
        found = {n: normal(z.read(n)) for n in z.namelist() if not n.endswith("/")}
    if not found:
        raise Fail(f"{os.path.basename(path)}: empty")
    return found


def inventory(alias):
    with tempfile.TemporaryDirectory() as tmp:
        export(alias, tmp)
        for kind, name in KINDS.items():
            found = entries(os.path.join(tmp, name))
            per = {}
            for entry in found:
                per.setdefault(entry.rsplit("/", 1)[-1], []).append(entry.split("/")[0])
            for setting, where in sorted(per.items()):
                where = f" in {','.join(sorted(where))}" if kind == "bucket" else ""
                print(f"{kind} {setting}: {len(per[setting])}{where}")


def compare(src, dst):
    bad = 0
    with tempfile.TemporaryDirectory() as tmp:
        export(src, os.path.join(tmp, "a"))
        export(dst, os.path.join(tmp, "b"))
        for kind, name in KINDS.items():
            a, b = (entries(os.path.join(tmp, side, name)) for side in "ab")
            diff = [("missing", n) for n in a.keys() - b.keys()]
            diff += [("extra", n) for n in b.keys() - a.keys()]
            diff += [("differs", n) for n in a.keys() & b.keys() if a[n] != b[n]]
            for what, entry in sorted(diff, key=lambda d: d[1]):
                print(f"{kind} {what}: {entry}")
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
                entries(path)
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
