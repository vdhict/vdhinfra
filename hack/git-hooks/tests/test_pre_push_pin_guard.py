#!/usr/bin/env python3
"""Tests for hack/git-hooks/pre-push-pin-guard.py (chg-2026-11-13-002, Argus wq-103 C3 G6 preventive, wq-140).

Synthetic temp git repos; the real pin guard is copied in. Needs PyYAML in this interpreter and kustomize or
kubectl on PATH (CI: ubuntu-latest has kubectl). Run: python3 hack/git-hooks/tests/test_pre_push_pin_guard.py
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
HELPER = pathlib.Path(os.environ.get("PREPUSH_PIN_GUARD_PATH", REPO_ROOT / "hack/git-hooks/pre-push-pin-guard.py"))
GUARD_SRC = REPO_ROOT / "hack/ops/pin-guard/cluster-wires-pin-guard.py"
SRC = "kubernetes/main/apps/mypka/wires/source"
SHA = "73c860ad758651c29efd63eb69a8dbbdb9654667"
URL = "ssh://git@forgejo-ssh.devtools.svc.cluster.local:22/VDHICT/cluster-wires.git"
ZERO = "0" * 40
G = ("git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")


def gitrepo(commit=True):
    ref = f"\n    branch: main\n    commit: {SHA}" if commit else "\n    branch: main"
    return textwrap.dedent(f"""\
        ---
        apiVersion: source.toolkit.fluxcd.io/v1
        kind: GitRepository
        metadata:
          name: cluster-wires
        spec:
          interval: 30m
          url: {URL}
          ref:""") + ref + "\n"


KUST = textwrap.dedent("""\
    ---
    apiVersion: kustomize.config.k8s.io/v1beta1
    kind: Kustomization
    resources:
      - ./gitrepository.yaml
    """)

JSON6902 = KUST + textwrap.dedent("""\
    patches:
      - target:
          kind: GitRepository
          name: cluster-wires
        patch: |
          - op: remove
            path: /spec/ref/commit
    """)


def sh(*a, cwd):
    return subprocess.run(list(a), cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class PrePushPinGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = pathlib.Path(self.tmp.name) / "repo"
        sh("git", "init", "-q", "-b", "main", str(self.r), cwd=self.tmp.name)
        self.write("hack/ops/pin-guard/cluster-wires-pin-guard.py", GUARD_SRC.read_text())
        self.write(f"{SRC}/kustomization.yaml", KUST)
        self.write(f"{SRC}/gitrepository.yaml", gitrepo())
        self.base = self.commit("base")
        sh("git", "update-ref", "refs/remotes/origin/main", self.base, cwd=self.r)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg):
        sh(*G, "add", "-A", cwd=self.r)
        sh(*G, "commit", "-q", "--allow-empty", "-m", msg, cwd=self.r)
        return sh("git", "rev-parse", "HEAD", cwd=self.r)

    def push(self, lsha, rsha=None, py=None, ref="refs/heads/main"):
        rsha = self.base if rsha is None else rsha
        env = dict(os.environ, PREPUSH_TEST="1", PIN_GUARD_PYTHON=py or sys.executable)
        p = subprocess.run([sys.executable, "-I", str(HELPER)], input=f"{ref} {lsha} {ref} {rsha}\n",
                           cwd=self.r, capture_output=True, text=True, env=env, timeout=600)
        self.out = p.stdout + p.stderr
        return p.returncode

    def test_pinned_change_passes(self):
        self.write(f"{SRC}/gitrepository.yaml", gitrepo().replace("30m", "10m"))
        self.assertEqual(self.push(self.commit("interval")), 0, self.out)
        self.assertIn("PIN-GUARD GREEN", self.out)

    def test_commit_removed_refused(self):
        self.write(f"{SRC}/gitrepository.yaml", gitrepo(commit=False))
        self.assertEqual(self.push(self.commit("unpin")), 1, self.out)
        self.assertIn("RED R1", self.out)

    def test_g1_json6902_remove_refused(self):
        self.write(f"{SRC}/kustomization.yaml", JSON6902)
        self.assertEqual(self.push(self.commit("patch")), 1, self.out)
        self.assertIn("RED R", self.out)

    def test_weakened_guard_cannot_pass_itself(self):
        self.write("hack/ops/pin-guard/cluster-wires-pin-guard.py",
                   'print("PIN-GUARD GREEN (repo): fake")\nraise SystemExit(0)\n')
        self.write(f"{SRC}/gitrepository.yaml", gitrepo(commit=False))
        self.assertEqual(self.push(self.commit("weaken + unpin")), 1, self.out)
        self.assertIn("[origin/main guard", self.out)

    # CI 2026-12-03 06:26Z: on Linux the guard copy sat at /tmp/<dir>/guard.py and crashed on its own --root
    # default (parents[3]); macOS temp paths are deep enough to hide it. The guard must run at repo depth.
    def test_guard_runs_at_repo_depth(self):
        self.write("hack/ops/pin-guard/cluster-wires-pin-guard.py", textwrap.dedent("""\
            import pathlib, sys
            f = pathlib.Path(__file__)
            ok = f.parts[-4:] == ("hack", "ops", "pin-guard", "cluster-wires-pin-guard.py") and len(f.parents) > 3
            print("PIN-GUARD GREEN (repo): depth probe" if ok else "RED depth probe: " + str(f.parts[-4:]))
            sys.exit(0 if ok else 1)
            """))
        self.assertEqual(self.push(self.commit("depth probe guard")), 0, self.out)
        self.assertIn("depth probe", self.out)

    # Dry run 2026-12-03 with PATH=/usr/bin first: /usr/bin/python3 imports a user-site PyYAML without -I, was
    # chosen, and the guard (run with -I) said "PyYAML missing" on a harmless push. The probe must use -I too.
    def test_yaml_probe_uses_isolated_mode(self):
        fake = pathlib.Path(self.tmp.name) / "pyfake"
        fake.write_text("#!/bin/sh\n"
                        "for a in \"$@\"; do [ \"$a\" = -I ] && { echo 'PIN-GUARD ERROR: PyYAML missing'; exit 2; }; done\n"
                        "exit 0\n")
        fake.chmod(0o755)
        env = dict(os.environ)
        env.pop("PREPUSH_TEST", None)
        self.write(f"{SRC}/gitrepository.yaml", gitrepo().replace("30m", "10m"))
        lsha = self.commit("interval")
        # not in test mode, so the real candidate list is used, with the fake as "sys.executable"
        p = subprocess.run([sys.executable, "-I", "-c",
                            "import sys; sys.executable = sys.argv[1]; sys.argv = [sys.argv[2]]; "
                            "exec(compile(open(sys.argv[0]).read(), sys.argv[0], 'exec'))", str(fake), str(HELPER)],
                           input=f"refs/heads/main {lsha} refs/heads/main {self.base}\n", cwd=self.r,
                           capture_output=True, text=True, env=env, timeout=600)
        self.assertNotIn("PyYAML missing", p.stdout + p.stderr)

    def test_no_verdict_names_the_cause(self):
        self.write("hack/ops/pin-guard/cluster-wires-pin-guard.py", 'raise IndexError("probe cause")\n')
        self.assertEqual(self.push(self.commit("crashing guard")), 1, self.out)
        self.assertIn("no verdict (IndexError: probe cause)", self.out)

    def test_checks_pushed_tree_not_working_tree(self):
        self.write(f"{SRC}/gitrepository.yaml", gitrepo(commit=False))
        red = self.commit("unpin")
        self.write(f"{SRC}/gitrepository.yaml", gitrepo())          # worktree green again, uncommitted
        self.assertEqual(self.push(red), 1, self.out)
        self.write(f"{SRC}/gitrepository.yaml", gitrepo().replace("30m", "5m"))
        green = self.commit("pinned again")
        self.write(f"{SRC}/gitrepository.yaml", gitrepo(commit=False))  # worktree red, uncommitted
        self.assertEqual(self.push(green, rsha=red), 0, self.out)

    def test_new_branch_red_refused(self):
        self.write(f"{SRC}/gitrepository.yaml", gitrepo(commit=False))
        self.assertEqual(self.push(self.commit("unpin"), rsha=ZERO, ref="refs/heads/topic"), 1, self.out)

    def test_unwatched_change_skips_without_python(self):
        self.write("docs/note.md", "text\n")
        self.assertEqual(self.push(self.commit("docs"), py="/nonexistent/python"), 0, self.out)

    def test_deletion_passes(self):
        self.assertEqual(self.push(ZERO, rsha=self.base, ref="refs/heads/topic"), 0, self.out)

    def test_no_yaml_python_fails_closed(self):
        self.write(f"{SRC}/gitrepository.yaml", gitrepo().replace("30m", "10m"))
        self.assertEqual(self.push(self.commit("interval"), py="/nonexistent/python"), 1, self.out)
        self.assertIn("fail closed", self.out)

    def test_hook_wires_the_helper(self):
        hook = (REPO_ROOT / "hack/git-hooks/pre-push").read_text()
        self.assertIn("pre-push-pin-guard.py", hook)
        self.assertIn("|| exit 1", hook)          # term scan red stops before; pin guard rc is the hook rc
        self.assertTrue(hook.rstrip().endswith("exit $?"))
        self.assertIn("pre-push-pin-guard.py", (REPO_ROOT / "hack/git-hooks/install.sh").read_text())


if __name__ == "__main__":
    if not (shutil.which("kustomize") or shutil.which("kubectl")):
        sys.exit("STOP: kustomize or kubectl needed (the guard renders, R6)")
    unittest.main(verbosity=2)
