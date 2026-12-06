"""Fixture tests for i9-chase-c1-export.py and i9-chase-c2-pull.py. Local bare repos only; never the real exchange.
Run: ~/.local/share/uv/python/cpython-3.14-macos-aarch64-none/bin/python3.14 -I hack/ops/test_i9_chase_c1_c2.py"""
import datetime as dt, importlib.util, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = Path(os.environ.get("CHASE_BIN", Path.home() / "pka-chase/bin"))
HOOK = Path(os.environ.get("C1_HOOK", Path.home() / "mypka-larry/vault/.claude/hooks/atlas-changes-since.py"))
sys.path.insert(0, str(BIN))
spec = importlib.util.spec_from_file_location("client_filter", BIN / "client_filter.py")
cf = importlib.util.module_from_spec(spec); spec.loader.exec_module(cf)
G = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]


def sh(*a, cwd=None, env=None):
    return subprocess.run(a, cwd=cwd, env=env, check=True, capture_output=True).stdout.decode()


def mk_exchange(root, files):
    bare = root / "ex.git"
    sh("git", "init", "-q", "--bare", "-b", "main", str(bare))
    w = root / "seedwork"
    sh("git", "clone", "-q", str(bare), str(w))
    for rel, data in files.items():
        (w / rel).parent.mkdir(parents=True, exist_ok=True)
        (w / rel).write_bytes(data)
    sh(*G, "add", "-A", cwd=w); sh(*G, "commit", "-q", "-m", "seed", cwd=w); sh("git", "push", "-q", "origin", "HEAD:main", cwd=w)
    return bare


def run(script, env, root):
    e = dict(os.environ, **env)
    return subprocess.run([sys.executable, "-I", str(HERE / script)], env=e, capture_output=True, cwd=root)


class C1(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.r = Path(self.t.name)
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ev = lambda c, e, p: json.dumps({"actor": "x", "chg": c, "event": e, "payload": p, "resource": "k8s.test", "ts": now})
        (self.r / "ch.jsonl").write_text("\n".join([
            ev("chg-2026-10-14-901", "requested", {"summary": "ordinary change"}),
            ev("chg-2026-10-14-902", "requested", {"summary": "work for zorbaclient delivery"}),
        ]) + "\n")
        (self.r / "terms").write_text(cf.render([cf.SENTINEL, cf.digest(["zorbaclient"])]))
        self.bare = mk_exchange(self.r, {"atlas/ops/other.txt": b"keep\n", "README": b"x\n"})
        self.env = dict(C1_EXCHANGE_URL=str(self.bare), C1_CHANGES=str(self.r / "ch.jsonl"), C1_HOOK=str(HOOK),
                        C1_TERMS=str(self.r / "terms"), C1_STATE=str(self.r / "st"), CHASE_BIN=str(BIN))

    def tearDown(self):
        self.t.cleanup()

    def show(self, path="atlas/ops/open-loop-changes.json"):
        return sh("git", "--git-dir", str(self.bare), "show", "main:" + path)

    def test_push_filter_and_one_path(self):
        p = run("i9-chase-c1-export.py", self.env, self.r); self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        body = self.show()
        self.assertIn("chg-2026-10-14-901", body); self.assertNotIn("902", body); self.assertNotIn("zorbaclient", body)
        files = sh("git", "--git-dir", str(self.bare), "diff", "--name-only", "HEAD~1", "HEAD").split()
        self.assertEqual(files, ["atlas/ops/open-loop-changes.json"])
        self.assertEqual(self.show("atlas/ops/other.txt"), "keep\n")

    def test_unchanged_makes_no_commit(self):
        run("i9-chase-c1-export.py", self.env, self.r)
        n1 = sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip()
        run("i9-chase-c1-export.py", self.env, self.r)
        self.assertEqual(sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip(), n1)

    def test_fence_missing_pushes_nothing(self):
        (self.r / "terms").unlink()
        n1 = sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip()
        p = run("i9-chase-c1-export.py", self.env, self.r); self.assertEqual(p.returncode, 3)
        self.assertEqual(sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip(), n1)

    def test_dry_never_pushes(self):
        n1 = sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip()
        p = run("i9-chase-c1-export.py", dict(self.env, C1_DRY="1"), self.r); self.assertEqual(p.returncode, 0)
        self.assertEqual(sh("git", "--git-dir", str(self.bare), "rev-list", "--count", "main").strip(), n1)


class C2(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.r = Path(self.t.name)
        d = "outbox/pka-chase/to-atlas/"
        self.bare = mk_exchange(self.r, {d + "20261014-0123456789abcdef.md": b"- A1 chase\n",
                                         d + "20261014-0123456789abcdee.md": b"- A1 chase\n",   # same content, other name
                                         d + "evil..md": b"x", d + "../x": b"y" if False else b"z"})
        self.env = dict(C2_EXCHANGE_URL=str(self.bare), C2_STATE=str(self.r / "st"), C2_HANDOFF=str(self.r / "ho"),
                        C2_TODAY="2026-10-14")

    def tearDown(self):
        self.t.cleanup()

    def files(self):
        d = self.r / "ho/2026-10-14"
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []

    def test_pull_dedupe_and_name_filter(self):
        p = run("i9-chase-c2-pull.py", self.env, self.r); self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.files(), ["2026-10-14-pka-chase-to-atlas-20261014-0123456789abcdee.md"])
        run("i9-chase-c2-pull.py", self.env, self.r)
        self.assertEqual(len(self.files()), 1)
        self.assertEqual((self.r / "ho/2026-10-14" / self.files()[0]).read_bytes(), b"- A1 chase\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
