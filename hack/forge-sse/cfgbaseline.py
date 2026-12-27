#!/usr/bin/env python3
"""Argus C6: prove that MinIO did not rewrite its config or IAM on the restart with the KMS key. READ-ONLY.

  cfgbaseline.py before FILE     write-once list "<sha8> <relative path>" of every file under /data/.minio.sys/config
  cfgbaseline.py after  FILE     re-read, compare with FILE: counts of same / changed / added / removed (names of changed
                                 files only, never content). Exit 0 = identical (config and IAM not rewritten).
Reads through `kubectl exec deploy/minio -- cat`. Prints no content, only 8-hex SHA-256 prefixes and paths.
"""
import hashlib
import os
import subprocess
import sys

K = os.environ.get("KUBECTL", "kubectl")
NS = os.environ.get("NS_MINIO", "storage")
BASE = "/data/.minio.sys/config"


def kx(cmd):
    p = subprocess.run([K, "-n", NS, "exec", "deploy/minio", "--", "sh", "-c", cmd], capture_output=True)
    if p.returncode != 0:
        raise SystemExit("kubectl exec failed (rc=%d)" % p.returncode)
    return p.stdout


def snapshot():
    cur, files = "", []
    for line in kx("cd %s && ls -R -1 -p" % BASE).decode().splitlines():
        if line.endswith(":"):
            cur = line[:-1].lstrip("./") if line != ".:" else ""
        elif line and not line.endswith("/"):
            files.append((cur + "/" + line).lstrip("/"))
    return {f: hashlib.sha256(kx("cat %s/%s" % (BASE, f))).hexdigest()[:8] for f in sorted(files)}


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("before", "after"):
        raise SystemExit(__doc__)
    mode, path = sys.argv[1], sys.argv[2]
    now = snapshot()
    if mode == "before":
        if os.path.exists(path):
            raise SystemExit("refuse: %s exists (write-once)" % path)
        with open(path, "w") as f:
            for name, h in now.items():
                f.write("%s %s\n" % (h, name))
        print("baseline: %d files under .minio.sys/config written to %s" % (len(now), path))
        return 0
    old = dict((l.split(" ", 1)[1].strip(), l.split(" ", 1)[0]) for l in open(path) if l.strip())
    changed = sorted(n for n in now if n in old and now[n] != old[n])
    added = sorted(n for n in now if n not in old)
    removed = sorted(n for n in old if n not in now)
    print("compare: same=%d changed=%d added=%d removed=%d" % (len(now) - len(changed) - len(added), len(changed), len(added), len(removed)))
    for label, lst in (("changed", changed), ("added", added), ("removed", removed)):
        for n in lst[:20]:
            print("  %s: %s" % (label, n))
    return 0 if not (changed or added or removed) else 1


if __name__ == "__main__":
    sys.exit(main())
