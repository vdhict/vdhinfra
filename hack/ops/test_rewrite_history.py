#!/usr/bin/env python3
"""Tests for hack/ops/rewrite_history.py and clean_repo.sh, with invented terms and a stub filter module.

    python3 -I hack/ops/test_rewrite_history.py [-v]

The stub client_filter has the three things the rewriter uses (MAX_N, load_terms, hits) over a plain term file of
invented words; no real term list, key or repo is touched. Needs git only.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
STUB = '''
import re
MAX_N = 8
def load_terms(path):
    return frozenset(l.strip() for l in open(path) if l.strip())
def hits(text, terms):
    t = re.sub(r"([a-z])([A-Z])", r"\\1 \\2", text).lower()
    w = re.findall(r"[a-z]+", t)
    return any(" ".join(w[i:i + n]) in terms for n in range(1, MAX_N + 1) for i in range(len(w) - n + 1))
'''
ENV = {**os.environ, "GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "d@x.invalid", "GIT_COMMITTER_NAME": "Dev",
       "GIT_COMMITTER_EMAIL": "d@x.invalid", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def git(d, *a, env=None, inp=None):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, check=True, env=env or ENV, input=inp).stdout


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        (self.t / "filter").mkdir()
        (self.t / "filter" / "client_filter.py").write_text(STUB)
        (self.t / "terms").write_text("zorbax\nquillfeather corp\n")
        self.src = self.t / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.src)], check=True, env=ENV)

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, msg, env=None):
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", msg, env=env)

    def bare(self):
        b = self.t / "src.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.src), str(b)], check=True, env=ENV)
        return b

    def run_rw(self, src, dst):
        return subprocess.run([sys.executable, "-I", str(HERE / "rewrite_history.py"), str(src), str(dst), "--terms",
                               str(self.t / "terms"), "--filter-dir", str(self.t / "filter")],
                              capture_output=True, text=True, env=ENV)

    def hit_anywhere(self, d):
        """True when any 'zorbax' or 'quillfeather corp' is left in objects, messages, authors, paths, refs."""
        out = git(d, "log", "--all", "--format=%an %ae %cn %B").decode().lower()
        out += git(d, "for-each-ref", "--format=%(refname)").decode().lower()
        out += git(d, "rev-list", "--all", "--objects").decode().lower()
        for sha in git(d, "rev-list", "--all", "--objects").decode().split("\n"):
            s = sha.split(" ")[0]
            if s and git(d, "cat-file", "-t", s).strip() == b"blob":
                out += git(d, "cat-file", "-p", s).decode("utf-8", "replace").lower()
        return "zorbax" in out or "quillfeather" in out


class Rewrite(Base):
    def build(self):
        (self.src / "docs").mkdir()
        (self.src / "docs" / "zorbax-notes.md").write_text("Notes for Zorbax and Quillfeather Corp.\nplain line\n")
        (self.src / "app.py").write_text("NAME = 'ZORBAX'\nprint('hi')\n")
        self.commit("first for Zorbax", env={**ENV, "GIT_AUTHOR_NAME": "Zorbax Dev"})
        git(self.src, "checkout", "-q", "-b", "feat/zorbax-work")
        (self.src / "b.txt").write_text("more\n")
        self.commit("second")
        git(self.src, "checkout", "-q", "main")
        return self.bare()

    def test_everything_with_a_hit_becomes_clean(self):
        b = self.build()
        self.assertTrue(self.hit_anywhere(b))
        r = self.run_rw(b, self.t / "clean.git")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.t / "clean.git"
        self.assertFalse(self.hit_anywhere(c))
        n = lambda d, *a: git(d, *a).decode().split()
        self.assertEqual(len(n(b, "rev-list", "--all")), len(n(c, "rev-list", "--all")))
        refs = lambda d: sorted(x.replace("zorbax", "X") for x in n(d, "for-each-ref", "--format=%(refname)"))
        self.assertEqual(len(refs(b)), len(refs(c)))
        self.assertEqual(refs(b).__len__(), 2)
        # a non-hitting line is untouched
        self.assertIn(b"plain line", git(c, "show", "main:app.py") + git(c, "cat-file", "-p", "main:docs/voorbeeldklant-notes.md"))

    def test_source_is_not_changed(self):
        b = self.build()
        before = git(b, "for-each-ref").decode()
        self.assertEqual(self.run_rw(b, self.t / "clean.git").returncode, 0)
        self.assertEqual(before, git(b, "for-each-ref").decode())

    def test_refuses_existing_dst(self):
        b = self.build()
        (self.t / "clean.git").mkdir()
        self.assertNotEqual(self.run_rw(b, self.t / "clean.git").returncode, 0)

    def test_clean_repo_passes_through_unchanged(self):
        (self.src / "a.txt").write_text("nothing here\n")
        self.commit("plain")
        b = self.bare()
        self.assertEqual(self.run_rw(b, self.t / "clean.git").returncode, 0)
        self.assertEqual(git(b, "rev-parse", "main"), git(self.t / "clean.git", "rev-parse", "main"))


class FailClosed(Base):
    def test_quoted_path_with_hit_fails(self):
        (self.src / 'zorbax "q".txt').write_text("x\n")
        self.commit("add")
        r = self.run_rw(self.bare(), self.t / "clean.git")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("quoted-path", r.stdout)
        self.assertFalse((self.t / "clean.git").exists())

    def test_binary_blob_with_hit_fails(self):
        (self.src / "x.bin").write_bytes(b"\xff\xfe\x00 zorbax \x80")
        self.commit("add")
        r = self.run_rw(self.bare(), self.t / "clean.git")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("binary-blob", r.stdout)
        self.assertFalse((self.t / "clean.git").exists())

    def test_binary_blob_without_hit_is_fine(self):
        (self.src / "x.bin").write_bytes(b"\xff\xfe\x00 nothing \x80")
        self.commit("add")
        self.assertEqual(self.run_rw(self.bare(), self.t / "clean.git").returncode, 0)


class Syntax(Base):
    """Python sources must still parse after the rewrite (invented words only)."""

    def src_py(self, name, text):
        (self.src / name).write_text(text)

    def rewritten(self, name):
        self.commit("add")
        c = self.t / "clean.git"
        r = self.run_rw(self.bare(), c)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('"py_parse_broken": 0', r.stdout)
        return git(c, "show", "main:" + name)

    def test_run_over_a_line_break_keeps_lines_and_parses(self):
        self.src_py("a.py", "def f(a, b=(\"x\",)):\n    # quillfeather\n    # corp\n    return {\"k\": 1,\n            \"j\": 2}\n")
        out = self.rewritten("a.py")
        compile(out, "a.py", "exec")
        self.assertEqual(out.count(b"\n"), 5)
        self.assertNotIn(b"quillfeather", out.lower())

    def test_run_over_string_quotes_parses(self):
        self.src_py("b.py", "X = (\"quillfeather\"\n     \"corp\")\nY = 'zorbax'\nZ = [\"quillfeather\", \"corp\"]\n")
        out = self.rewritten("b.py")
        compile(out, "b.py", "exec")
        self.assertNotIn(b"quillfeather", out.lower())
        self.assertNotIn(b"zorbax", out.lower())

    def test_run_over_escape_and_comma_parses(self):
        self.src_py("c.py", "S = \"quillfeather\\ncorp\"\nT = (\"x quillfeather\",\n     \"corp y\")\n")
        compile(self.rewritten("c.py"), "c.py", "exec")

    def test_guard_fails_exit_2_when_a_rewrite_breaks_a_file(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("rh", HERE / "rewrite_history.py")
        rh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rh)
        self.src_py("d.py", "A = 1\nB = 'zorbax'\n")
        self.src_py("e.py", "this is not python (\n")  # never parsed before: not counted
        self.commit("add")
        b = self.bare()

        class Breaking:
            def blob(self, data):
                return data + b"\nB = (\n"

        self.assertEqual(rh.parse_regressions(Breaking(), str(b)), (1, 1))
        # whole run: a rewriter that breaks files makes main() return 2 and remove dst
        orig = rh.Rewriter.blob
        rh.Rewriter.blob = lambda self, d: d + b"\nB = (\n" if d.startswith(b"A = 1") else orig(self, d)
        try:
            argv = [str(b), str(self.t / "clean.git"), "--terms", str(self.t / "terms"), "--filter-dir",
                    str(self.t / "filter")]
            self.assertEqual(rh.main(argv), 2)
        finally:
            rh.Rewriter.blob = orig
        self.assertFalse((self.t / "clean.git").exists())


class Script(Base):
    def test_clean_repo_sh_prints_counts_only(self):
        (self.src / "a.txt").write_text("hello Zorbax\n")
        self.commit("m")
        b = self.bare()
        env = {**ENV, "PATH": os.environ["PATH"]}
        r = subprocess.run(["bash", str(HERE / "clean_repo.sh"), str(b), str(self.t / "w"), str(self.t / "terms")],
                           capture_output=True, text=True, env={**env, "PKA_FILTER_DIR": str(self.t / "filter")})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("commits=1", r.stdout)
        self.assertIn("tip main: a.txt +1 -1", r.stdout)
        self.assertNotIn("zorbax", (r.stdout + r.stderr).lower())


if __name__ == "__main__":
    unittest.main()
