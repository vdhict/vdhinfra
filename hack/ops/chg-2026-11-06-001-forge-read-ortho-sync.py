#!/usr/bin/env python3
"""chg-2026-11-06-001 (tsk-2026-10-30-123): read collaborator `pka-mini-read` on VDHICT/ortho-sync (Larry 052957).

The repo holds code only (scan 06-11: 42 files, 18 commits, client-term 0, gitleaks clean). Same route, readback and
undo as chg-2026-11-04-006, whose functions this reuses: CLI token deleted in a finally block (401), API permission
before/after, ls-remote via forge-read, and a real push via forge-read that the pre-receive hook must decline.
Usage: chg-2026-11-06-001-forge-read-ortho-sync.py <probe-git-dir> [--undo]
Nothing secret is printed.
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("grant", os.path.join(HERE, "chg-2026-11-04-006-forge-read-passkey.py"))
grant = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grant)

grant.CHG = "chg-2026-11-06-001"
grant.REPOS = ["VDHICT/ortho-sync"]
probe_dir = sys.argv[1]
os.path.expanduser = lambda p, _real=os.path.expanduser: probe_dir if p == "~/Code/pka-wires/passkey-point" else _real(p)
sys.argv = [sys.argv[0]] + sys.argv[2:]

if __name__ == "__main__":
    grant.main()
