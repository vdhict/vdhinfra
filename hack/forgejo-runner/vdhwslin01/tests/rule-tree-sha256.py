#!/usr/bin/env python3
"""wq-204: rule tree sha256 of an extracted semgrep-rules tree, the same way
passkey-point 2d18851 scripts/compliance/sast.ts computes it
(assertRegularTree + ruleTreeSha256): every .yaml/.yml file under the given
dirs, "<sha256 of file>  <path relative to root>", sorted, joined with \\n plus
a final \\n, sha256 of that. A non-regular entry (link, FIFO) is an error.

    python3 -I rule-tree-sha256.py <root> <dir>...   -> prints the hex digest
"""
import hashlib
import os
import re
import sys


def regular(d):
    for e in os.scandir(d):
        if e.is_dir(follow_symlinks=False):
            regular(e.path)
        elif not e.is_file(follow_symlinks=False):
            sys.exit(f"not a regular file: {e.path}")


def files(d):
    out = []
    for e in os.listdir(d):
        p = os.path.join(d, e)
        out += files(p) if os.path.isdir(p) else [p]
    return out


def main():
    root, dirs = sys.argv[1], sys.argv[2:]
    if not dirs:
        sys.exit("usage: rule-tree-sha256.py <root> <dir>...")
    regular(root)
    lines = sorted(
        f"{hashlib.sha256(open(f, 'rb').read()).hexdigest()}  {os.path.relpath(f, root)}"
        for d in dirs for f in files(os.path.join(root, d)) if re.search(r"\.ya?ml$", f))
    print(hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest())


main()
