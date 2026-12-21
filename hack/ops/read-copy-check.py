#!/usr/bin/env python3
"""Check an ops read copy (OPS_READ_COPY directory) before a reader is pointed at it, and keep checking it.

Usage: read-copy-check.py [--init] [--max-age-min N] DIR
  --init   create DIR (an absolute path ending in /ops, outside every git checkout) with mode 700 (a parent it has to create too).
Checks (prints counts and file names only, never log content):
  1 DIR is absolute, named ops, lies outside any git checkout, is a real directory (no symlink), mode 700, owned by us
  2 changes.jsonl, incidents.jsonl and cmdb.yaml exist as regular files (opslog writes 444, the 700 directory keeps others out), not writable by group or other
  3 the stamp .read-copy-ok (written by opslog.py after a drain that fetched and placed the copy) is not older than
    N minutes (default 45: three drain runs of 15). File mtime is no freshness signal, opslog rewrites only on change.
Exit: 0 fresh, 1 stale or stamp missing, 2 setup wrong. Run it from the heartbeat check of the drain job.
"""
import argparse
import os
import stat
import sys
import time

NAMES = ("changes.jsonl", "incidents.jsonl", "cmdb.yaml")
STAMP = ".read-copy-ok"


def in_checkout(target):
    d = os.path.realpath(target)
    while not os.path.lexists(os.path.join(d, ".git")):
        if d == os.path.dirname(d):
            return None
        d = os.path.dirname(d)
    return d


def setup_problems(d):
    out = []
    if not os.path.isabs(d) or os.path.basename(d.rstrip("/")) != "ops":
        return ["not an absolute path ending in /ops"]
    if os.path.islink(d):
        return ["is a symlink"]
    if not os.path.isdir(d):
        return ["does not exist (run with --init)"]
    if in_checkout(d):
        out.append("lies inside a git checkout")
    st = os.stat(d)
    if st.st_uid != os.getuid():
        out.append("not owned by the current user")
    if stat.S_IMODE(st.st_mode) != 0o700:
        out.append(f"mode {stat.S_IMODE(st.st_mode):o}, want 700")
    for n in NAMES:
        p = os.path.join(d, n)
        try:
            m = os.lstat(p)
        except OSError:
            out.append(f"{n} missing")
            continue
        if not stat.S_ISREG(m.st_mode):
            out.append(f"{n} is not a regular file")
        elif m.st_mode & 0o022:
            out.append(f"{n} is writable by group or other")
    return out


def init(d):
    if not os.path.isabs(d) or os.path.basename(d.rstrip("/")) != "ops":
        print("read-copy-check: STOP: not an absolute path ending in /ops")
        return 2
    parent = os.path.dirname(d.rstrip("/"))
    if in_checkout(parent):
        print("read-copy-check: STOP: lies inside a git checkout")
        return 2
    fresh = not os.path.isdir(parent)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    os.makedirs(d, mode=0o700, exist_ok=True)
    if fresh:                                  # never tighten a parent that others already use
        os.chmod(parent, 0o700)
    os.chmod(d, 0o700)
    print(f"read-copy-check: created {d} (700)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--max-age-min", type=float, default=45)
    a = ap.parse_args(argv)
    d = a.dir.rstrip("/") or "/"
    if a.init:
        rc = init(d)
        if rc:
            return rc
        print("read-copy-check: waiting for the first drain (no files yet)")
        return 0
    probs = setup_problems(d)
    if probs:
        print(f"read-copy-check: SETUP: {len(probs)} problem(s): " + "; ".join(probs))
        return 2
    try:
        age = (time.time() - os.stat(os.path.join(d, STAMP)).st_mtime) / 60
    except OSError:
        print(f"read-copy-check: STALE: no {STAMP} stamp")
        return 1
    if age > a.max_age_min:
        print(f"read-copy-check: STALE: stamp {age:.0f} min old, limit {a.max_age_min:.0f}")
        return 1
    print(f"read-copy-check: ok, stamp {age:.0f} min old, {len(NAMES)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
