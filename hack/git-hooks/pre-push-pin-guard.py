#!/usr/bin/env python3
"""Pre-push cluster-wires pin guard (chg-2026-11-13-002, Argus wq-103 C3 G6 "preventive", wq-140 2026-12-03).

Called by hack/git-hooks/pre-push after the term scan, with the pre-push ref lines on stdin
("<local ref> <local sha> <remote ref> <remote sha>"). For every pushed ref whose range touches kubernetes/ or
hack/ops/pin-guard/, the PUSHED tree (git archive, not the working tree) is checked by
  (a) the pin guard as it is in the pushed commit, and
  (b) the pin guard as it is on origin/main (the reviewed one), so a commit cannot weaken the guard and pass itself.
Both must be GREEN (repo mode, with render). Anything else refuses the push.

Why: Flux deploys vdhinfra main whatever CI says. CI is detective; this hook stops the commit before it lands.
A deliberate guard relaxation therefore needs its own reviewed route (Argus), never `--no-verify` (forbidden).

FAIL CLOSED: no Python with PyYAML, no renderer (kustomize / kubectl), no guard in either tree, an unknown
origin/main or a git error = refused. Prints only guard verdict lines (file paths, never file content).
Test overrides (PIN_GUARD_PYTHON) only count when PREPUSH_TEST=1. Tests: hack/git-hooks/tests/.
"""
from __future__ import annotations

import io
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile

GUARD = "hack/ops/pin-guard/cluster-wires-pin-guard.py"
WATCH = ("kubernetes", "hack/ops/pin-guard")
ZERO = "0" * 40
TEST = os.environ.get("PREPUSH_TEST") == "1"


def die(msg: str) -> None:
    sys.stderr.write("pre-push pin-guard: BLOCKED (fail closed): %s\n" % msg)
    sys.exit(1)


def git(*a: str, check: bool = True, text: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(("git", "-c", "core.quotepath=off") + a, capture_output=True, text=text)
    if check and p.returncode:
        die("git %s failed" % a[0])
    return p


def python_with_yaml() -> list[str]:
    cands: list[list[str]] = []
    if TEST and os.environ.get("PIN_GUARD_PYTHON"):
        return os.environ["PIN_GUARD_PYTHON"].split()
    cands.append([sys.executable])
    if shutil.which("uv"):
        cands.append(["uv", "run", "--no-project", "--quiet", "--with", "pyyaml==6.0.2", "python"])
    for c in cands:
        try:
            # probe with -I exactly as the guard runs: /usr/bin/python3 sees a user-site PyYAML without -I only
            # (dry run 2026-12-03: picked, then "PIN-GUARD ERROR: PyYAML missing" on a harmless push)
            if subprocess.run(c + ["-I", "-c", "import yaml"], capture_output=True, timeout=180).returncode == 0:
                return c
        except (OSError, subprocess.TimeoutExpired):
            continue
    die("no python with PyYAML (install uv, or pyyaml for %s)" % sys.executable)
    return []


def renderer_env(top: str) -> dict:
    env = os.environ.copy()
    if shutil.which("kustomize") or shutil.which("kubectl"):
        return env
    if shutil.which("mise"):
        for tool in ("kustomize", "kubectl"):
            p = subprocess.run(["mise", "which", tool], cwd=top or None, capture_output=True, text=True)
            if p.returncode == 0 and p.stdout.strip():
                env["PATH"] = os.path.dirname(p.stdout.strip()) + os.pathsep + env.get("PATH", "")
                return env
    die("no kustomize or kubectl to render the wires source")
    return env


def blob(rev: str, path: str) -> bytes | None:
    p = git("show", "%s:%s" % (rev, path), check=False, text=False)
    return p.stdout if p.returncode == 0 else None


def extract(rev: str, dest: pathlib.Path) -> None:
    p = git("archive", "--format=tar", rev, "--", "kubernetes", check=False, text=False)
    if p.returncode:
        die("git archive of the pushed tree failed")
    with tarfile.open(fileobj=io.BytesIO(p.stdout)) as t:
        if hasattr(tarfile, "data_filter"):
            t.extractall(dest, filter="data")
        else:  # pragma: no cover - python < 3.12
            t.extractall(dest)


def main() -> int:
    refs = [l.split() for l in sys.stdin.read().splitlines() if l.strip()]
    top = git("rev-parse", "--show-toplevel", check=False).stdout.strip()
    todo: list[str] = []
    for r in refs:
        if len(r) != 4:
            die("unexpected pre-push input")
        _, lsha, _, rsha = r
        if lsha == ZERO:
            continue                                   # deletion: nothing new reaches Flux
        if rsha == ZERO or git("cat-file", "-e", rsha + "^{commit}", check=False).returncode:
            if git("rev-parse", "--verify", "-q", "origin/main", check=False).returncode:
                die("origin/main unknown, cannot compute the range")
            base = git("merge-base", "origin/main", lsha).stdout.strip()
        else:
            base = rsha
        changed = git("diff", "--name-only", base, lsha, "--", *WATCH).stdout.strip()
        if changed and lsha not in todo:
            todo.append(lsha)
    if not todo:
        return 0

    py = python_with_yaml()
    env = renderer_env(top)
    red = False
    for sha in todo:
        guards: list[tuple[str, bytes]] = []
        pushed = blob(sha, GUARD)
        main_guard = blob("origin/main", GUARD) if not git("rev-parse", "--verify", "-q", "origin/main",
                                                           check=False).returncode else None
        if pushed is not None:
            guards.append(("pushed", pushed))
        if main_guard is not None and main_guard != pushed:
            guards.append(("origin/main", main_guard))
        if not guards:
            die("pin guard missing in %s and on origin/main" % sha[:12])
        with tempfile.TemporaryDirectory(prefix="prepush-pin-guard-") as d:
            root = pathlib.Path(d) / "tree"
            root.mkdir()
            extract(sha, root)
            for label, code in guards:
                # Same depth as in the repo: the guard computes its --root default as parents[3] at parse time,
                # which raised IndexError for a shallow /tmp/<dir>/guard.py on Linux (CI 2026-12-03 06:26Z).
                g = pathlib.Path(d) / ("guard-" + label.replace("/", "-")) / GUARD
                g.parent.mkdir(parents=True)
                g.write_bytes(code)
                p = subprocess.run(py + ["-I", str(g), "--root", str(root)], capture_output=True, text=True,
                                   env=env, timeout=300)
                for line in (p.stdout or "").splitlines():
                    if line.startswith(("RED ", "PIN-GUARD")):
                        print("pre-push pin-guard [%s guard on %s]: %s" % (label, sha[:12], line))
                if p.returncode != 0:
                    red = True
                    if not p.stdout.strip():
                        tail = (p.stderr or "").strip().splitlines()[-1:] or ["-"]
                        print("pre-push pin-guard [%s guard on %s]: exit %d, no verdict (%s)" % (
                            label, sha[:12], p.returncode, tail[0][:160]))
    if red:
        sys.stderr.write("pre-push pin-guard: push refused (cluster-wires pin guard not GREEN). Fix the pin; a red "
                         "pin guard on main is an L7 revoke trigger (docs/runbooks/forge-deploy-key-revoke.md). "
                         "Do NOT use --no-verify (forbidden).\n")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - fail closed
        die("error (%s)" % type(e).__name__)
