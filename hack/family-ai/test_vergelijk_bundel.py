#!/usr/bin/env python3
"""Offline tests for hack/family-ai/vergelijk-bundel.py (no decryption, no key, synthetic data only).

    python3 -I hack/family-ai/test_vergelijk_bundel.py [-v]

The script runs in a temp git repo with a fake `sops` first on PATH. The committed "encrypted" file only holds a label;
the fake sops reads it from stdin and prints the made-up Secret with that label. HOME and TMPDIR are empty directories
inside the watched tree and TMPDIR is read-only, so a file written anywhere the script would normally write is seen.
"""
import base64
import gzip
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "vergelijk-bundel.py"
LURE = "LOKWAARDE-zeepaard-4711"
CODE = "plugins/zoek/__init__.py"
PRIVATE = "plugins/zoek/instellingen.json"
FAKE_SOPS = """#!/bin/sh
[ "$*" = "-d --input-type yaml --output-type json /dev/stdin" ] || exit 99
label=---
while [ "$label" = --- ]; do read -r label; done
[ "$label" != interrupt ] || { kill -INT $PPID; exec sleep 30; }
[ "$label" != broken ] || { echo "$FAKE_LURE" >&2; echo "$FAKE_LURE"; exit 128; }
exec cat "$FAKE_DIR/$label.json"
"""
BASE = {"config.yaml": b"c: 1\n", "SOUL.md": b"soul\n", CODE: b"code = 1\n", "plugins/zoek/plugin.yaml": b"name: zoek\n",
        PRIVATE: b'{"namen": ["x"]}\n'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def entry(name, data=b"", **kw):
    i = tarfile.TarInfo(name)
    i.size, i.mode, i.uid, i.gid, i.uname, i.gname = len(data), 0o644, 10000, 10000, "hermes", "hermes"
    for k, v in kw.items():
        setattr(i, k, v)
    return i, data


def targz(entries, tail=b""):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for i, data in entries:
            t.addfile(i, io.BytesIO(data))
    return gzip.compress(buf.getvalue() + tail, 1)


def bundle(files, extra=(), sums=None, meta=None, tail=b""):
    """tar.gz as build-bundle.sh makes it; meta = {name: TarInfo overrides}."""
    if sums is None:
        sums = "".join(f"{sha(d)}  {n}\n" for n, d in sorted(files.items())).encode()
    meta = meta or {}
    return targz([entry(n, d, **meta.get(n, {})) for n, d in [("SHA256SUMS", sums), *sorted(files.items())]]
                 + list(extra), tail)


def secret(raw, outer=None, **more):
    b64 = lambda b: base64.b64encode(b).decode()
    outer = f"{sha(raw)}  bundle.tar.gz\n" if outer is None else outer
    return {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "family-ai-hermes-profiel-bundle"}, "type": "Opaque",
            "data": {"bundle.tar.gz": b64(raw), "bundle.tar.gz.sha256": b64(outer.encode())}, **more}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = t = Path(tmp.name).resolve()
        self.repo = t / "repo"
        self.script = self.repo / "hack/family-ai" / NAME
        self.script.parent.mkdir(parents=True)
        shutil.copy(HERE / NAME, self.script)
        self.enc = self.repo / "kubernetes/main/apps/family-ai/hermes/profiel-test/bundle.sops.yaml"
        self.enc.parent.mkdir(parents=True)
        for d in ("bin", "home", "tmp", "fake"):
            (t / d).mkdir()
        (t / "bin/sops").write_text(FAKE_SOPS)
        (t / "bin/sops").chmod(0o755)
        self.env = {"PATH": f"{t / 'bin'}:{os.environ['PATH']}", "HOME": str(t / "home"), "TMPDIR": str(t / "tmp"),
                    "FAKE_DIR": str(t / "fake"), "FAKE_LURE": LURE, "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", "-b", "main")
        self.old = self.commit("old")
        self.new = self.commit("new")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        (t / "tmp").chmod(0o500)
        self.addCleanup((t / "tmp").chmod, 0o700)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
                              env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, label):
        self.enc.write_text(label + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", label)
        return self.git("rev-parse", "HEAD")

    def put(self, label, value):
        value = value if isinstance(value, dict) else secret(value)
        (self.t / "fake" / f"{label}.json").write_text(json.dumps(value))

    def tree(self):
        return {str(p): (p.lstat().st_mtime_ns, p.lstat().st_size) for p in self.t.rglob("*")}

    def run_script(self, *args, script=None):
        before = self.tree()
        r = subprocess.run([sys.executable, "-I", str(script or self.script), *map(str, args)], cwd=self.t,
                           env=self.env, capture_output=True, text=True,
                           preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.assertEqual(before, self.tree(), "nothing may be written to disk")
        self.assertNotIn("Traceback", r.stderr)
        return r

    def compare(self, old, new, *more):
        self.put("old", old)
        self.put("new", new)
        return self.run_script(self.old, self.new, "test", *more)

    def refused(self, r, why):
        self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
        self.assertEqual(len(r.stderr.splitlines()), 1)
        self.assertIn(why, r.stderr)


class Compare(Base):
    def test_equal(self):
        r = self.compare(bundle(BASE), bundle(BASE))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("totaal: 5 gelijk, 0 anders, 0 nieuw, 0 weg; rechten of eigenaar anders: 0", r.stdout)
        self.assertIn("profiel-test: GELIJK", r.stdout)

    def test_equal_when_only_time_and_order_differ(self):
        meta = {n: {"mtime": 1700000000} for n in BASE}
        self.assertEqual(self.compare(bundle(BASE), bundle(BASE, meta=meta)).returncode, 0)

    def test_code_file_differs_shows_both_hashes(self):
        changed = b"code = 2\n"
        r = self.compare(bundle(BASE), bundle({**BASE, CODE: changed}))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{CODE}: anders, rechten en eigenaar gelijk, {sha(BASE[CODE])[:8]} -> {sha(changed)[:8]}\n", r.stdout)
        self.assertIn("4 gelijk, 1 anders", r.stdout)

    def test_new_and_removed(self):
        less = {k: v for k, v in BASE.items() if k != PRIVATE}
        r = self.compare(bundle(less), bundle(BASE))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{PRIVATE}: nieuw\n", r.stdout)
        r = self.compare(bundle(BASE), bundle(less))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{PRIVATE}: weg\n", r.stdout)

    def test_mode_and_owner(self):
        for change in ({"mode": 0o755}, {"uid": 0}, {"gid": 0}, {"uname": "root"}, {"gname": "root"}):
            for name in ("config.yaml", "SHA256SUMS"):
                with self.subTest(change=change, name=name):
                    r = self.compare(bundle(BASE), bundle(BASE, meta={name: change}))
                    self.assertEqual(r.returncode, 1)
                    line = next(x for x in r.stdout.splitlines() if x.startswith(name + ":"))
                    self.assertIn("rechten en eigenaar anders", line)
                    self.assertIn("5 gelijk, 0 anders", r.stdout)

    def test_directory_entries(self):
        dirs = [entry("plugins", type=tarfile.DIRTYPE), entry("plugins/zoek", type=tarfile.DIRTYPE)]
        self.assertEqual(self.compare(bundle(BASE, dirs), bundle(BASE, dirs)).returncode, 0)
        r = self.compare(bundle(BASE), bundle(BASE, dirs))
        self.assertEqual(r.returncode, 1)
        self.assertIn("plugins/zoek: nieuw", r.stdout)


class Cluster(Base):
    """Exit 0 must mean that the cluster gets the same thing (Argus M1 on PR 401)."""

    def two_documents(self, first, second):
        decoy = secret(bundle(BASE), metadata={"name": "afleider"})
        self.put("old", bundle(BASE))
        self.put("decoy", decoy)
        self.put("real", bundle({**BASE, CODE: b"code = 2\n"}))
        return self.run_script(self.old, self.commit(f"{first}\n---\n{second}"), "test")

    def test_decoy_in_front(self):
        self.refused(self.two_documents("decoy", "real"), "meer dan een YAML-document in de nieuwe bundel")

    def test_second_document_behind(self):
        self.refused(self.two_documents("old", "decoy"), "meer dan een YAML-document")
        self.put("new", bundle(BASE))
        for n, text in enumerate(("new\n---\nreal", "new\n--- {kind: Secret}", "new\n...\nreal", "new\r---\rreal",
                                  "# c\n---\nnew\n---\nreal", "---\n---\nnew", "new\u2028---\u2028real", "new\n---")):
            with self.subTest(n):
                self.refused(self.run_script(self.old, self.commit(text), "test"), "meer dan een YAML-document")

    def test_one_leading_marker_is_fine(self):
        self.put("old", bundle(BASE))
        self.put("new", bundle(BASE))
        r = self.run_script(self.old, self.commit("---\nnew"), "test")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_other_name_or_kind(self):
        raw = bundle(BASE)
        for label, more in (("name", {"metadata": {"name": LURE}}), ("no metadata", {"metadata": None}),
                            ("kind", {"kind": "ConfigMap"})):
            for side in ("oude", "nieuwe"):
                with self.subTest(label, side=side):
                    bad = secret(raw, **more)
                    r = self.compare(*((bad, raw) if side == "oude" else (raw, bad)))
                    self.refused(r, f"de {side} bundel is niet het verwachte Secret")
                    self.assertNotIn(LURE, r.stderr)

    def test_metadata_or_type_differs(self):
        raw = bundle(BASE)
        name = "family-ai-hermes-profiel-bundle"
        for more in ({"type": LURE}, {"metadata": {"name": name, "namespace": LURE}},
                     {"metadata": {"name": name, "annotations": {"a": LURE}}}, {"immutable": True}, {"apiVersion": LURE}):
            with self.subTest(more=more):
                r = self.compare(raw, secret(raw, **more))
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("metadata of type van het Secret: anders\n", r.stdout)
                self.assertIn("profiel-test: VERSCHIL", r.stdout)
                self.assertNotIn(LURE, r.stdout + r.stderr)


class Exits(Base):
    def test_help_is_never_success(self):
        for args in (("--help",), ("-h",), (self.old, self.new, "test", "--help")):
            with self.subTest(args=args):
                r = self.run_script(*args)
                self.assertEqual((r.returncode, r.stderr), (2, ""))
                self.assertIn("openbare repo of in een pull request", " ".join(r.stdout.split()))

    def test_interrupt(self):
        self.put("old", bundle(BASE))
        r = self.run_script(self.old, self.commit("interrupt"), "test")
        self.refused(r, "FOUT: afgebroken")

    def test_unexpected_error_only_gives_the_kind(self):
        (self.t / "bin/sops").chmod(0o644)
        self.env["PATH"] = f"{self.t / 'bin'}:/usr/bin:/bin"
        if shutil.which("sops", path="/usr/bin:/bin"):
            self.skipTest("a system sops would be found")
        r = self.run_script(self.old, self.new, "test")
        self.refused(r, "FOUT: onverwacht (PermissionError)")
        self.assertNotIn(str(self.t), r.stderr)

    def test_git_show_never_uses_textconv(self):
        ns = {"__name__": "onder_test", "__file__": str(self.script)}
        exec(compile(self.script.read_text(), str(self.script), "exec"), ns)
        ns["git"] = lambda *args: args
        self.assertIn("--no-textconv", ns["show"]("ref", "pad"))


class Refuse(Base):
    def test_unsafe_members(self):
        link = {"type": tarfile.SYMTYPE, "linkname": "config.yaml"}
        for label, extra, why in (
                ("symlink", entry("plugins/l", **link), "link of ander bijzonder"),
                ("hardlink", entry("plugins/l", **{**link, "type": tarfile.LNKTYPE}), "link of ander bijzonder"),
                ("fifo", entry("plugins/l", type=tarfile.FIFOTYPE), "link of ander bijzonder"),
                ("dotdot", entry("plugins/../x"), "'..' in een pad"),
                ("absolute", entry("/plugins/x"), "absoluut pad"),
                ("duplicate", entry("config.yaml", b"c: 1\n"), "dubbele naam"),
                ("duplicate with ./", entry("./config.yaml", b"c: 1\n"), "dubbele naam"),
                ("outside list", entry("state.db"), "buiten de toegestane lijst"),
                (".env", entry("plugins/x/.env"), "buiten de toegestane lijst"),
                ("auth.json", entry("plugins/x/auth.json"), "buiten de toegestane lijst"),
                ("newline", entry("plugins/a\nb"), "buiten de toegestane lijst"),
                ("plugins as file", entry("plugins"), "verwisseld")):
            for side in ("oude", "nieuwe"):
                with self.subTest(label, side=side):
                    good, bad = bundle(BASE), bundle(BASE, [extra])
                    r = self.compare(*((bad, good) if side == "oude" else (good, bad)))
                    self.refused(r, why)
                    self.assertIn(side + " bundel", r.stderr)

    def test_sums(self):
        good = "".join(f"{sha(d)}  {n}\n" for n, d in sorted(BASE.items()))
        for label, sums, why in (("wrong", good.replace(sha(BASE[PRIVATE]), "0" * 64), "klopt niet met de inhoud"),
                                 ("missing line", good.split("\n", 1)[1], "dekt niet precies"),
                                 ("extra line", good + "0" * 64 + "  plugins/x.py\n", "dekt niet precies"),
                                 ("double line", good + good.splitlines()[0] + "\n", "dubbel"),
                                 ("garbage", LURE, "onleesbaar")):
            with self.subTest(label):
                r = self.compare(bundle(BASE), bundle(BASE, sums=sums.encode()))
                self.refused(r, why)
                self.assertNotIn(LURE, r.stderr)
        self.refused(self.compare(bundle(BASE), targz([entry(n, d) for n, d in BASE.items()])), "SHA256SUMS ontbreekt")

    def test_bundle_hash_and_shape(self):
        raw = bundle(BASE)
        self.refused(self.compare(raw, secret(raw, outer="0" * 64 + "  bundle.tar.gz\n")), "bundelhash klopt niet")
        self.refused(self.compare(raw, secret(raw, outer="")), "bundelhash klopt niet")
        self.refused(self.compare(raw, secret(b"no tar " + LURE.encode())), "geen leesbaar tar.gz")
        self.refused(self.compare(raw, secret(raw[:-40])), "geen leesbaar tar.gz")
        self.refused(self.compare(raw, bundle(BASE, tail=b"x" * 512)), "achter in de bundel")
        self.refused(self.compare(raw, secret(raw, stringData={"bundle.tar.gz": LURE})), "onverwachte velden")
        self.refused(self.compare(raw, {"data": {"PLACEHOLDER": LURE}}), "onverwachte velden")
        self.refused(self.compare(raw, {"kind": LURE}), "niet de verwachte vorm")

    def test_arguments(self):
        for args in ((self.old, self.new, "5"), (self.old, self.new), (self.old, self.new, "../test"),
                     (self.old, self.new, "test", "--" + LURE)):
            with self.subTest(args=args):
                r = self.run_script(*args)
                self.refused(r, "gebruik:")
                self.assertNotIn(LURE, r.stderr)
        for ref in ("main", "HEAD~1", "--help=x", "0" * 40):
            with self.subTest(ref=ref):
                self.assertEqual(self.run_script(self.old, ref, "test").returncode, 2)
        self.put("old", bundle(BASE))
        self.refused(self.run_script(self.old, self.new, "1"), "geen bundel voor dit profiel in de oude commit")

    def test_place(self):
        self.put("old", bundle(BASE))
        self.put("new", bundle(BASE))
        wt = self.t / "wt"
        self.git("worktree", "add", "-q", "--detach", str(wt))
        self.refused(self.run_script(self.old, self.new, "test", script=wt / "hack/family-ai" / NAME), "vanuit een worktree")
        self.git("switch", "-q", "-c", "other")
        self.refused(self.run_script(self.old, self.new, "test"), "niet op main")
        self.git("switch", "-q", "main")
        self.assertEqual(self.run_script(self.old, self.new, "test").returncode, 0)
        with self.script.open("a") as f:
            f.write("# changed\n")
        self.refused(self.run_script(self.old, self.new, "test"), "niet gelijk aan de versie op origin/main")


class Leaks(Base):
    def assert_clean(self, r, *values):
        for v in values:
            for needle in (v.decode().strip(), sha(v)[:8], sha(v.strip())[:8], base64.b64encode(v).decode()[:12]):
                self.assertNotIn(needle, r.stdout + r.stderr)

    def test_private_names_outside_the_list_are_not_shown(self):
        hidden = ("plugins/zoek/lokvogel.json", "plugins/lokvogel/instellingen.json", "plugins/zoek/lokvogel/x.txt")
        files = {**BASE, **{n: b"x\n" for n in hidden}}
        dirs = [entry("plugins/lokvogel", type=tarfile.DIRTYPE), entry("plugins/zoek", type=tarfile.DIRTYPE)]
        for old, new, status in ((bundle(files, dirs), bundle(files, dirs), "gelijk"),
                                 (bundle(BASE), bundle(files, dirs), "nieuw"), (bundle(files, dirs), bundle(BASE), "weg")):
            r = self.compare(old, new)
            self.assertNotIn("lokvogel", r.stdout + r.stderr)
            for i in (1, 2, 3, 4):
                self.assertIn(f"prive bestand {i}: {status}", r.stdout)
            self.assertIn(f"{PRIVATE}: gelijk", r.stdout)
            self.assertIn("plugins/zoek: ", r.stdout)

    def test_private_values_and_hashes_never_shown(self):
        for name in ("config.yaml", "SOUL.md", PRIVATE, "plugins/zoek/lijst.txt", "plugins/zoek/x.py.json"):
            with self.subTest(name):
                a, b = (LURE + "-a\n").encode(), (LURE + "-b\n").encode()
                rest = {k: v for k, v in BASE.items() if k != name}
                pairs = ((bundle({**BASE, name: a}), bundle({**BASE, name: b}), "anders"),
                         (bundle({**BASE, name: a}), bundle({**BASE, name: a}), "gelijk"),
                         (bundle(rest), bundle({**BASE, name: b}), "nieuw"), (bundle({**BASE, name: a}), bundle(rest), "weg"))
                for old, new, status in pairs:
                    r = self.compare(old, new)
                    shown = "prive bestand 1" if name in ("plugins/zoek/lijst.txt", "plugins/zoek/x.py.json") else name
                    self.assertIn(f"{shown}: {status}", r.stdout)
                    self.assertNotIn(LURE, r.stdout + r.stderr)
                    self.assert_clean(r, a, b)
                bad = bundle({**BASE, name: a}, sums=b"0" * 64 + b"  config.yaml\n")
                r = self.compare(bundle(BASE), bad)
                self.assertEqual(r.returncode, 2)
                self.assert_clean(r, a)

    def test_hash_only_on_code_lines(self):
        files = {**BASE, "plugins/a/b/c.py": b"c\n"}
        r = self.compare(bundle(files), bundle(files))
        shown = {x.split(":")[0] for x in r.stdout.splitlines() if x.rsplit(", ", 1)[-1] in {sha(d)[:8] for d in files.values()}}
        self.assertEqual(shown, {CODE, "plugins/zoek/plugin.yaml", "plugins/a/b/c.py"})

    def test_sops_failure_only_gives_the_exit_code(self):
        broken = self.commit("broken")
        self.put("old", bundle(BASE))
        r = self.run_script(self.old, broken, "test")
        self.refused(r, "sops faalde op de nieuwe bundel, exitcode 128")
        self.assertNotIn(LURE, r.stderr)

    def test_unreadable_sops_output_is_not_quoted(self):
        self.put("old", bundle(BASE))
        (self.t / "fake/new.json").write_text(LURE)
        r = self.run_script(self.old, self.new, "test")
        self.refused(r, "niet de verwachte vorm")
        self.assertNotIn(LURE, r.stderr)


class Source(Base):
    def setUp(self):
        super().setUp()
        self.src = self.t / "src"
        for n, d in BASE.items():
            p = self.src / n
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(d)

    def run_source(self):
        return self.compare(bundle(BASE), bundle(BASE), "--bron", self.src)

    def test_equal_to_source(self):
        (self.src / "plugins/zoek/test_zoek.py").write_text("not shipped\n")
        r = self.run_source()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("gelijk aan bron: ja"), 2)

    def test_private_source_is_not_compared(self):
        (self.src / PRIVATE).write_text("other\n")
        self.assertEqual(self.run_source().returncode, 0)

    def test_source_differs_missing_or_extra(self):
        (self.src / CODE).write_text("code = 1 \n")
        r = self.run_source()
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stdout, f"{CODE}: gelijk, .*gelijk aan bron: nee")
        (self.src / CODE).unlink()
        self.assertRegex(self.run_source().stdout, f"{CODE}: gelijk, .*gelijk aan bron: nee")
        (self.src / CODE).write_bytes(BASE[CODE])
        (self.src / "plugins/zoek/extra.py").write_text("x\n")
        r = self.run_source()
        self.assertEqual(r.returncode, 1)
        self.assertIn("plugins/zoek/extra.py: wel in de bron, niet in de nieuwe bundel", r.stdout)

    def test_source_link_or_missing_directory(self):
        (self.src / CODE).unlink()
        (self.src / CODE).symlink_to(self.src / "SOUL.md")
        self.refused(self.run_source(), "link in de bronmap")
        r = self.run_script(self.old, self.new, "test", "--bron", self.t / LURE)
        self.refused(r, "bronmap bestaat niet")
        self.assertNotIn(LURE, r.stderr)


if __name__ == "__main__":
    unittest.main()
