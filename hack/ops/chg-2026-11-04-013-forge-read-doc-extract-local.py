#!/usr/bin/env python3
"""chg-2026-11-04-013 (tsk-2026-10-30-133): read collaborator `pka-mini-read` on VDHICT/doc-extract-local (Mack 155639).

The repo holds code and synthetic fixtures only (scan chg-2026-11-04-011: 0 client-term hits). Same route, readback and
undo as chg-2026-11-04-006, whose functions this reuses: CLI token deleted in a finally block (401), API permission
before/after, ls-remote via forge-read, and a real push via forge-read that the pre-receive hook must decline.
Usage: chg-2026-11-04-013-forge-read-doc-extract-local.py <probe-git-dir> [--undo]
Nothing secret is printed.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("grant", os.path.join(HERE, "chg-2026-11-04-006-forge-read-passkey.py"))
grant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grant)

grant.CHG = "chg-2026-11-04-013"
grant.REPOS = ["VDHICT/doc-extract-local"]
probe_dir = sys.argv[1]
os.path.expanduser = lambda p, _real=os.path.expanduser: probe_dir if p == "~/Code/pka-wires/passkey-point" else _real(p)
sys.argv = [sys.argv[0]] + sys.argv[2:]

if __name__ == "__main__":
    grant.main()
